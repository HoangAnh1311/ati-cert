import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import socket
import sqlite3
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional
from urllib.parse import quote

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import barcode, cert_import, config, draft_export, db, docgen, fuse, images, label_evidence, matcher, pool, request_import, sequence, vision, verify
from .storage import storage
from .astra import forget_device, router as astra_router
from .routes_cfg import router as cfg_router

log = logging.getLogger("gskt")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

STATIC_DIR = config.STATIC_DIR
COOKIE = "gskt_session"
ORIGINAL_SUFFIXES = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
    ".heic": "image/heic", ".heif": "image/heif", ".tif": "image/tiff", ".tiff": "image/tiff",
}
queue: "asyncio.Queue[str]" = asyncio.Queue()
MAX_BODY = config.MAX_UPLOAD_MB * 1024 * 1024 + 1024 * 1024
TOMBSTONE_DAYS = 7
normalize_slots: Optional[asyncio.Semaphore] = None


# ---------- catalog ----------

def load_catalog() -> list:
    catalog = db.kv_get("catalog")
    if catalog is None:
        catalog = json.loads(config.SEED_CATALOG_PATH.read_text(encoding="utf-8"))
        db.kv_set("catalog", catalog)
    return catalog


# ---------- certificates ----------

def new_certificate_data() -> dict:
    return {"info": dict(docgen.DEFAULT_INFO), "groups": [], "chips": {}, "placed": {}}


def get_cert(cert_id: str) -> dict:
    row = db.query_one("SELECT * FROM certificates WHERE id=?", (cert_id,))
    if not row:
        raise HTTPException(404, "Không tìm thấy chứng thư")
    return {
        "id": row["id"],
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "exported_at": row["exported_at"],
        "data": json.loads(row["data"]),
    }


def find_group(cert_data: dict, group_id: str) -> dict:
    for group in cert_data.get("groups", []):
        if group.get("id") == group_id:
            return group
    raise HTTPException(400, "Danh mục không tồn tại")


# ---------- auth ----------

def sign(expiry: int) -> str:
    mac = hmac.new(config.SECRET.encode(), str(expiry).encode(), hashlib.sha256).hexdigest()
    return f"{expiry}.{mac}"


def valid_session(token: str) -> bool:
    try:
        expiry_s, _ = token.split(".", 1)
        expiry = int(expiry_s)
    except (ValueError, AttributeError):
        return False
    return expiry > time.time() and hmac.compare_digest(sign(expiry), token)


# ---------- background work ----------

def _failure(exc: BaseException) -> Optional[str]:
    """'down' (unreachable), 'overloaded' (timeout / shedding load), 'transient' (other 5xx, dropped connection) or None."""
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        return "down"
    if isinstance(exc, httpx.TimeoutException):
        return "overloaded"
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        return "overloaded" if code in (429, 503, 504) else "transient" if code >= 500 or code == 408 else None
    return "transient" if isinstance(exc, httpx.TransportError) else None


class VisionGate:
    """Caps concurrent vision calls: halves the cap when the server times out or sheds load, grows it back by one
    after `limit` successes in a row, and holds all calls while the server is unreachable."""

    def __init__(self, size: int):
        self.size = self.limit = max(1, size)
        self.active = self.streak = 0
        self.last_ok = 0.0
        self.up = True
        self.cond = asyncio.Condition()

    @asynccontextmanager
    async def slot(self):
        async with self.cond:
            await self.cond.wait_for(lambda: self.up and self.active < self.limit)
            self.active += 1
        outcome = None
        try:
            yield
            outcome = "ok"
        except BaseException as exc:
            outcome = _failure(exc)
            raise
        finally:
            async with self.cond:
                self.active -= 1
                self._record(outcome)
                self.cond.notify_all()

    def _record(self, outcome: Optional[str]) -> None:
        if outcome == "ok":
            self.last_ok = time.monotonic()
            self.streak += 1
            if self.limit < self.size and self.streak >= self.limit:
                self.limit, self.streak = self.limit + 1, 0
        elif outcome == "overloaded":
            self.limit, self.streak = max(1, self.limit // 2), 0
            log.warning("vision server overloaded, concurrency now %d/%d", self.limit, self.size)
        elif outcome == "down" and self.up:
            self.up = False
            log.warning("vision server unreachable, holding vision calls until it answers")
            asyncio.ensure_future(self._wait_until_up())

    async def _wait_until_up(self) -> None:
        while not await probe_vision():
            await asyncio.sleep(5)
        async with self.cond:
            self.up = True
            self.cond.notify_all()
        log.info("vision server reachable again")


gate: Optional[VisionGate] = None
_probe = {"at": -1e9, "ok": False, "task": None}
tries: dict = {}
inflight: dict = {}
active: set = set()
finishing: set = set()

# Blue/green deploys (scripts/deploy.sh) run two instances on one data dir for a while: both serve requests, but only the
# holder of the "worker" lease analyses images, purges and adopts orphaned imports, so no image is read twice. The holder
# renews the lease row; a successor takes it when it expires or the holder's pid is gone; a draining holder (SIGTERM)
# finishes the analyses under way and then releases it.
INSTANCE = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"
db.execute("CREATE TABLE IF NOT EXISTS leases (name TEXT PRIMARY KEY, owner TEXT NOT NULL, expires REAL NOT NULL)")
lease = {"held": False, "renewed": 0.0, "draining": False}
claiming = threading.Event()  # set while this instance holds the lease and is not draining (lifespan starts it cleared)
claiming.set()
queued: set = set()  # in the queue or with a worker
again: set = set()  # enqueued while with a worker: queue it once more when the worker is done
delayed: set = set()  # waiting out a retry backoff


def _alive(owner: str) -> bool:
    """False only when the owner ran on this host and its pid is gone."""
    host, _, rest = owner.partition(":")
    pid = rest.split(":")[0]
    if host != socket.gethostname() or not pid.isdigit():
        return True
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def _lease_try() -> bool:
    """Take or renew the worker lease: compare-and-swap on the owner seen, so two contenders cannot both win."""
    now = time.time()
    row = db.query_one("SELECT owner, expires FROM leases WHERE name='worker'")
    if not row:
        db.execute("INSERT OR IGNORE INTO leases(name, owner, expires) VALUES('worker', ?, ?)", (INSTANCE, now + config.LEASE_TTL))
    elif row["owner"] == INSTANCE or row["expires"] < now or not _alive(row["owner"]):
        db.execute("UPDATE leases SET owner=?, expires=? WHERE name='worker' AND owner=?", (INSTANCE, now + config.LEASE_TTL, row["owner"]))
    row = db.query_one("SELECT owner FROM leases WHERE name='worker'")
    return bool(row) and row["owner"] == INSTANCE


def _lease_tick() -> None:
    now = time.time()
    try:
        held = _lease_try() if lease["held"] or not lease["draining"] else False
        if held:
            lease["renewed"] = now
    except sqlite3.Error:
        log.warning("worker lease: database error", exc_info=True)
        held = lease["held"] and now - lease["renewed"] < config.LEASE_TTL / 2
    if held and not lease["held"]:
        log.info("worker lease taken by %s: this instance runs the image queue", INSTANCE)
    elif lease["held"] and not held:
        log.warning("worker lease lost: stopping image work here")
        claiming.clear()
        cancel_inflight(list(inflight))
    lease["held"] = held
    if held and not lease["draining"]:
        claiming.set()
        scan_work()
    _beat_imports()


async def lease_loop() -> None:
    while True:
        await asyncio.sleep(config.WORK_SCAN if lease["held"] else min(0.5, config.WORK_SCAN))
        _lease_tick()


def enqueue(image_id: str) -> None:
    if image_id in queued:
        again.add(image_id)
        return
    queued.add(image_id)
    queue.put_nowait(image_id)


def _undelay(image_id: str) -> None:
    delayed.discard(image_id)
    enqueue(image_id)


def scan_work() -> None:
    """Lease holder: queue every unfinished image nobody here is on (rows uploaded through the other instance, analyses
    a previous holder handed over), and adopt orphaned imports."""
    busy = queued | delayed | {i for i, _ in active}
    for row in db.query("SELECT id FROM images WHERE status IN ('pending', 'analyzing') AND purged=0"):
        if row["id"] not in busy:
            enqueue(row["id"])
    adopt_imports()


async def probe_vision() -> bool:
    try:
        async with httpx.AsyncClient(timeout=config.VISION_HEALTH_TIMEOUT) as client:
            resp = await client.get(f"{config.VISION_BASE_URL}/models", headers={"Authorization": f"Bearer {config.VISION_API_KEY}"})
        ok = resp.status_code == 200
    except httpx.HTTPError:
        ok = False
    _probe.update(at=time.monotonic(), ok=ok)
    return ok


async def vision_ready() -> bool:
    """A vision call succeeded recently, or /models answers within VISION_HEALTH_TIMEOUT (busy servers answer slowly)."""
    if gate and not gate.up:
        return False
    if gate and time.monotonic() - gate.last_ok < 120:
        return True
    if time.monotonic() - _probe["at"] > 10:
        if not _probe["task"] or _probe["task"].done():
            _probe["task"] = asyncio.ensure_future(probe_vision())
        await asyncio.shield(_probe["task"])
    return _probe["ok"]


class Discarded(Exception):
    """The image was deleted or retried while its AI step was running."""


async def _cancellable(image_id: str, coro):
    task = asyncio.ensure_future(coro)
    inflight[image_id] = task
    try:
        await asyncio.wait({task})
    finally:
        if inflight.get(image_id) is task:
            del inflight[image_id]
        task.cancel()
    if task.cancelled():
        raise Discarded()
    return task.result()


def cancel_inflight(ids) -> None:
    for image_id in ids:
        task = inflight.get(image_id)
        if task:
            task.cancel()


def _set_error(image_id: str, attempt, message: str) -> None:
    db.execute("UPDATE images SET status='error', error=? WHERE id=? AND attempt=?", (message, image_id, attempt))
    tries.pop((image_id, attempt), None)


def _retry_later(image_id: str, attempt: int, exc: Exception, kind: str) -> None:
    name = f"HTTP {exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
    if kind == "down":
        log.warning("vision server unreachable (%s), requeueing %s", name, image_id)
        db.execute("UPDATE images SET status='pending' WHERE id=? AND attempt=?", (image_id, attempt))
        enqueue(image_id)
        return
    n = tries[(image_id, attempt)] = tries.get((image_id, attempt), 0) + 1
    if n > config.VISION_RETRIES:
        log.warning("vision gave up on %s after %d tries (%s)", image_id, n, name)
        _set_error(image_id, attempt, f"AI quá tải, chưa đọc được sau {n} lần thử ({name}) – bấm “Cho AI đọc lại” sau ít phút")
        return
    delay = config.VISION_RETRY_BASE * 2 ** (n - 1)
    log.warning("vision %s for %s, retry %d/%d in %.0fs", name, image_id, n, config.VISION_RETRIES, delay)
    if db.execute("UPDATE images SET status='pending' WHERE id=? AND attempt=?", (image_id, attempt)):
        delayed.add(image_id)
        asyncio.get_running_loop().call_later(delay, _undelay, image_id)


async def _decode_barcodes(jpeg: bytes) -> list:
    """CPU-only, independent of vision. A decoder failure must not skip matching or SN checks."""
    try:
        return await asyncio.to_thread(barcode.decode, jpeg)
    except Exception:
        log.warning("barcode decoding failed", exc_info=True)
        return []


async def analyze_image(image_id: str, client: httpx.AsyncClient) -> None:
    row = db.query_one("SELECT * FROM images WHERE id=?", (image_id,))
    if not row or row["purged"] or row["status"] not in ("pending", "analyzing"):
        return
    attempt = row["attempt"]
    cert = db.query_one("SELECT data FROM certificates WHERE id=?", (row["cert_id"],))
    group = next((g for g in json.loads(cert["data"])["groups"] if g["id"] == row["group_id"]), None) if cert else None
    pooled, for_group = None, None
    if cert and not row["group_id"]:
        pool_item, pooled, for_group = pool.vision_context(json.loads(cert["data"]), row)
        group = {"item": pool_item}
    if not group:
        return _set_error(image_id, attempt, "Danh mục đã bị xoá")
    if not row["key_main"]:
        return _set_error(image_id, attempt, "Ảnh đã xoá sau khi AI đọc, upload lại để đọc lại")
    item = group.get("item") or {}
    owned = None
    symbols = None
    try:
        async with gate.slot():
            # re-read inside the slot: the image may have been retried, finished or deleted while this waited
            row = db.query_one("SELECT * FROM images WHERE id=?", (image_id,))
            if not claiming.is_set() or not row or row["purged"] or row["status"] not in ("pending", "analyzing") or not row["key_main"]:
                raise Discarded()
            attempt = row["attempt"]
            if (image_id, attempt) in active:
                raise Discarded()
            owned = (image_id, attempt)
            active.add(owned)
            db.execute("UPDATE images SET status='analyzing' WHERE id=? AND attempt=?", (image_id, attempt))
            jpeg = await asyncio.to_thread(storage.read, row["key_main"])
            if not claiming.is_set():
                raise Discarded()
            symbols = asyncio.create_task(_decode_barcodes(jpeg))
            reading = vision.analyze(jpeg, item, client) if pooled is None else vision.analyze(jpeg, item, client, rows=pooled)
            result = await _cancellable(image_id, reading)
            if for_group is not None:
                result["for_group"] = for_group
    except BaseException as exc:
        if symbols is not None:
            symbols.cancel()
        active.discard(owned)
        if not isinstance(exc, Exception):
            raise
        if isinstance(exc, Discarded) or not db.query_one("SELECT 1 FROM images WHERE id=? AND attempt=?", (image_id, attempt)):
            return
        kind = _failure(exc)
        if kind:
            return _retry_later(image_id, attempt, exc, kind)
        log.exception("vision failed for %s", image_id)
        return _set_error(image_id, attempt, f"AI chưa đọc được: {type(exc).__name__}")
    task = asyncio.ensure_future(_finish(image_id, attempt, result, item, jpeg, row["key_main"], client, symbols, pooled is not None))
    finishing.add(task)
    task.add_done_callback(finishing.discard)


async def _finish(image_id: str, attempt: int, result: dict, item: dict, jpeg: bytes, key_main: str, client,
                  symbols: asyncio.Task, pooled: bool = False) -> None:
    """OCR grounding and label matching (incl. throttled web lookups) run outside the vision slots."""
    try:
        try:
            result = await _cancellable(image_id, verify.ground(result, jpeg, verify.known_codes(item)))
            result = barcode.reconcile(result, barcode.fields(await _cancellable(image_id, symbols)))
            if not pooled:
                result = await _cancellable(image_id, matcher.refine(result, item, client, gate.slot))
            result = await _cancellable(image_id, _second_look(image_id, result, jpeg, client))
        except Discarded:
            return
        except Exception:
            log.exception("grounding/matching failed for %s, requiring independent verification", image_id)
        try:
            result = await _cancellable(image_id, verify.confirm_photo(result, jpeg))
        except Discarded:
            return
        drop_main = config.IMAGE_STORE == "none"
        updated = db.execute(
            "UPDATE images SET status='done', ai=?, error=NULL" + (", key_main=NULL" if drop_main else "") + " WHERE id=? AND attempt=?",
            (json.dumps(result, ensure_ascii=False), image_id, attempt),
        )
        tries.pop((image_id, attempt), None)
        if updated and drop_main:
            await asyncio.to_thread(storage.delete, key_main)
    finally:
        symbols.cancel()
        active.discard((image_id, attempt))


async def _second_look(image_id: str, result: dict, jpeg: bytes, client) -> dict:
    """One focused re-read of this photo while its JPEG is still at hand, when its label's serial stays look-alike
    ambiguous over the group's shots (app.fuse); stored as ai["reread"], it settles or keeps the doubt."""
    if not result.get("sn") or result.get("sn_list"):
        return result
    row = db.query_one("SELECT cert_id, group_id FROM images WHERE id=?", (image_id,))
    cert = row and db.query_one("SELECT data FROM certificates WHERE id=?", (row["cert_id"],))
    group = next((g for g in json.loads(cert["data"]).get("groups") or [] if g["id"] == row["group_id"]), None) if cert else None
    if not group or not group.get("item"):
        return result
    mine = [{**i, "status": "done", "ai": result} if i["id"] == image_id else i for i in
            (db.image_to_dict(r) for r in db.query("SELECT * FROM images WHERE cert_id=? AND group_id=? AND purged=0", (row["cert_id"], row["group_id"])))]
    kinds = sequence.resolve(mine, group["item"])["kinds"]
    ask = fuse.resolve(mine, group["item"], kinds, fuse.patterns(), _units(group)).get(image_id, {}).get("reread")
    if not ask:
        return result
    try:
        async with gate.slot():
            again = await vision.reread(jpeg, ask["sn"], result.get("sn_marker") or "", ask["doubt"], client)
    except Exception:
        log.warning("re-read failed for %s", image_id, exc_info=True)
        return result
    log.info("re-read %s: %s -> %s (%s)", image_id, ask["sn"], again["sn"], again["where"])
    return {**result, "reread": again}


async def vision_worker(client: httpx.AsyncClient) -> None:
    while True:
        image_id = await queue.get()
        try:
            # without the lease the row just stays pending: the holder's scan_work picks it up
            if claiming.is_set():
                await analyze_image(image_id, client)
        except Exception:
            log.exception("vision worker failed for %s", image_id)
        finally:
            queued.discard(image_id)
            queue.task_done()
            if image_id in again:
                again.discard(image_id)
                if claiming.is_set():
                    enqueue(image_id)


def purge_expired() -> None:
    cutoff = time.time() - config.RETENTION_DAYS * 86400
    rows = db.query(
        """SELECT i.* FROM images i JOIN certificates c ON c.id = i.cert_id
           WHERE c.status='exported' AND c.exported_at < ? AND i.created_at < c.exported_at AND i.purged=0""",
        (cutoff,),
    )
    for row in rows:
        for key in (row["key_main"], row["key_thumb"], row["key_original"]):
            storage.delete(key)
        db.execute("UPDATE images SET purged=1 WHERE id=?", (row["id"],))
    if rows:
        log.info("purged %d expired images", len(rows))
    db.execute("DELETE FROM deleted_images WHERE deleted_at < ?", (time.time() - TOMBSTONE_DAYS * 86400,))
    removed = cert_import.purge_pairs()
    if removed:
        log.info("purged %d expired request/draft pair records", removed)
    expired = {r["id"] for r in db.query("SELECT id FROM certificates WHERE status='exported' AND exported_at < ?", (cutoff,))}
    known = {r["id"] for r in db.query("SELECT id FROM certificates")}
    if draft_export.purge_bases(expired, known):
        log.info("purged expired draft documents")


async def retention_loop() -> None:
    last = 0.0
    while True:
        if claiming.is_set() and time.time() - last > 6 * 3600:
            last = time.time()
            try:
                await asyncio.to_thread(purge_expired)
            except Exception:
                log.exception("retention job failed")
        await asyncio.sleep(60)


async def drain() -> None:
    """Shutdown (SIGTERM from a deploy or restart; uvicorn has already finished the open requests): stop taking images,
    finish the analyses under way, hand the queue to the next lease holder, then give own imports up to DRAIN_IMPORT s
    before handing them over too (released jobs are adopted and restarted by the holder)."""
    lease["draining"] = True
    claiming.clear()
    end = time.monotonic() + config.DRAIN_VISION
    if active:
        log.info("draining: finishing %d analyses before handing the queue over", len(active))
    while active and time.monotonic() < end:
        await asyncio.sleep(0.1)
    if active:
        log.warning("draining: %d analyses still running after %.0f s, handing them over unfinished", len(active), config.DRAIN_VISION)
        cancel_inflight(list(inflight))
        for _ in range(50):
            if not active:
                break
            await asyncio.sleep(0.1)
    if lease["held"]:
        _release_lease()
        log.info("worker lease released")
    end = time.monotonic() + config.DRAIN_IMPORT
    if import_tasks:
        log.info("draining: waiting for %d import(s)", len(import_tasks))
    while import_tasks and time.monotonic() < end:
        await asyncio.sleep(0.2)
    left = dict(import_tasks)
    for task in left.values():
        task.cancel()
    await asyncio.gather(*left.values(), return_exceptions=True)
    for job_id in left:
        job = _job_load(job_id)
        if job and job.get("status") == "running" and job.get("owner") == INSTANCE:
            _job_save(job_id, {**job, "owner": None})
    if left:
        log.warning("draining: handed %d unfinished import(s) over: %s", len(left), ", ".join(left))


def _release_lease() -> None:
    db.execute("DELETE FROM leases WHERE name='worker' AND owner=?", (INSTANCE,))
    lease["held"] = False


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global gate, normalize_slots
    load_catalog()
    if not images.HEIC:
        log.error("HEIC/HEIF uploads are DISABLED: pillow-heif is missing (pip install pillow-heif)")
    gate = VisionGate(config.VISION_CONCURRENCY)
    normalize_slots = asyncio.Semaphore(config.NORMALIZE_CONCURRENCY)
    claiming.clear()
    client = httpx.AsyncClient(timeout=config.VISION_TIMEOUT)
    tasks = [asyncio.create_task(vision_worker(client)) for _ in range(config.VISION_CONCURRENCY)]
    tasks.append(asyncio.create_task(retention_loop()))
    _prune_imports()
    # a lone instance takes the free lease at once, queues the unfinished images and resumes imports, as before
    _lease_tick()
    if not lease["held"]:
        log.info("standby: another instance holds the worker lease")
    tasks.append(asyncio.create_task(lease_loop()))
    yield
    await drain()
    for task in tasks + list(finishing) + list(import_tasks.values()):
        task.cancel()
    await client.aclose()


app = FastAPI(title="GSKT – Chứng thư giám định", lifespan=lifespan)


@app.middleware("http")
async def require_login(request: Request, call_next):
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > MAX_BODY:
        return JSONResponse({"detail": f"File vượt quá {config.MAX_UPLOAD_MB} MB"}, status_code=413, headers={"Connection": "close"})
    path = request.url.path
    public = path in ("/", "/api/login", "/api/me") or path.startswith("/static/")
    if path == "/api/astra/device" and request.method == "POST":
        # The terminal has a device-scoped bearer, not a browser login.
        if not length.isdigit() or int(length) > 4096:
            return JSONResponse({"detail": "Invalid heartbeat size"}, status_code=413)
        public = True
    if config.APP_PASSWORD and not public and not valid_session(request.cookies.get(COOKIE, "")):
        return JSONResponse({"detail": "Chưa đăng nhập"}, status_code=401)
    response = await call_next(request)
    if path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


# ---------- routes: auth ----------

@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


@app.post("/api/login")
async def login(payload: dict):
    if not hmac.compare_digest(str(payload.get("password", "")).encode(), config.APP_PASSWORD.encode()):
        await asyncio.sleep(1.0)
        raise HTTPException(401, "Sai mật khẩu")
    expiry = int(time.time()) + config.SESSION_DAYS * 86400
    response = JSONResponse({"ok": True})
    response.set_cookie(COOKIE, sign(expiry), max_age=config.SESSION_DAYS * 86400, httponly=True, samesite="lax", secure=True)
    return response


@app.post("/api/logout")
def logout(request: Request):
    response = JSONResponse({"ok": True})
    response.delete_cookie(COOKIE)
    forget_device(request, response)
    return response


@app.get("/api/me")
async def me(request: Request):
    if not config.APP_PASSWORD:
        return {"logged_in": True, "auth": False}
    return {"logged_in": valid_session(request.cookies.get(COOKIE, "")), "auth": True}


@app.get("/api/health")
async def health():
    pending = db.query_one("SELECT COUNT(*) AS n FROM images WHERE status IN ('pending', 'analyzing') AND purged=0")["n"]
    return {"vision": await vision_ready(), "queue": pending, "retention_days": config.RETENTION_DAYS, "store": config.IMAGE_STORE,
            "ui": ui_version(), "heic": images.HEIC, "vision_concurrency": gate.limit if gate else None, "imports": len(import_tasks),
            "role": "draining" if lease["draining"] else "worker" if lease["held"] else "standby",
            "release": os.getenv("GSKT_RELEASE", ""), "pid": os.getpid()}


def ui_version() -> str:
    match = re.search(r"app\.js\?v=(\w+)", (STATIC_DIR / "index.html").read_text(encoding="utf-8"))
    return match.group(1) if match else ""


# ---------- routes: catalog ----------

@app.get("/api/catalog")
async def get_catalog():
    return load_catalog()


@app.put("/api/catalog")
async def put_catalog(catalog: list):
    keys = [item.get("key", "").strip() for item in catalog]
    if any(not k for k in keys) or len(set(keys)) != len(keys):
        raise HTTPException(400, "Mỗi model cần có mã (key) riêng, không trùng")
    for item in catalog:
        acc_keys = [str(a.get("key") or "").strip() for a in item.get("phu_kien") or []]
        if any(not k or k == "main" for k in acc_keys) or len(set(acc_keys)) != len(acc_keys):
            raise HTTPException(400, f"Thiết bị đi kèm của {item['key']} cần mã (key) riêng, không trùng")
    db.kv_set("catalog", catalog)
    return catalog


# ---------- routes: certificates ----------

@app.get("/api/certs")
async def list_certs():
    rows = db.query("SELECT id, data, status, created_at, updated_at, exported_at FROM certificates ORDER BY updated_at DESC")
    out = []
    for row in rows:
        data = json.loads(row["data"])
        info = data.get("info", {})
        count = db.query_one("SELECT COUNT(*) AS n FROM images WHERE cert_id=?", (row["id"],))["n"]
        out.append({
            "id": row["id"], "so": info.get("so", ""), "don_vi": info.get("don_vi", ""), "ngay": info.get("ngay", ""),
            "groups": len(data.get("groups", [])), "images": count, "status": row["status"],
            "updated_at": row["updated_at"], "exported_at": row["exported_at"],
        })
    return out


@app.post("/api/certs")
async def create_cert():
    cert_id = uuid.uuid4().hex[:12]
    now = db.now()
    db.execute("INSERT INTO certificates(id, data, status, created_at, updated_at) VALUES(?, ?, 'draft', ?, ?)",
               (cert_id, json.dumps(new_certificate_data(), ensure_ascii=False), now, now))
    return get_cert(cert_id)


@app.get("/api/certs/{cert_id}")
async def read_cert(cert_id: str):
    return get_cert(cert_id)


@app.put("/api/certs/{cert_id}")
async def update_cert(cert_id: str, data: dict):
    cert = get_cert(cert_id)
    db.execute("UPDATE certificates SET data=?, updated_at=? WHERE id=?", (json.dumps(data, ensure_ascii=False), db.now(), cert_id))
    try:
        fuse.learn(cert_id, data, exported=cert["status"] == "exported")
    except Exception:
        log.exception("learning SN shapes failed")
    return {"ok": True, "updated_at": db.now()}


@app.delete("/api/certs/{cert_id}")
async def delete_cert(cert_id: str):
    get_cert(cert_id)
    ids = [r["id"] for r in db.query("SELECT id FROM images WHERE cert_id=?", (cert_id,))]
    db.execute("DELETE FROM images WHERE cert_id=?", (cert_id,))
    db.execute("DELETE FROM certificates WHERE id=?", (cert_id,))
    db.execute("DELETE FROM deleted_images WHERE cert_id=?", (cert_id,))
    fuse.forget(cert_id)
    draft_export.delete_bases(cert_id)
    cancel_inflight(ids)
    await asyncio.to_thread(storage.delete_prefix, f"certificates/{cert_id}")
    return {"ok": True}


def _output_cert(cert_id):
    cert = get_cert(cert_id)
    label_evidence.check_output(cert_id, cert["data"])
    return cert


@app.get("/api/certs/{cert_id}/preview")
async def preview(cert_id: str):
    cert = await asyncio.to_thread(_output_cert, cert_id)
    return await asyncio.to_thread(pool.warn, cert_id, docgen.build_preview(cert["data"]))


@app.get("/api/stats/labels")
async def label_stats():
    feedback = db.kv_get(matcher.FEEDBACK_KEY, []) or []
    fixed = [f for f in feedback if f.get("ai") != f.get("final")]
    corrections: dict = {}
    for f in fixed:
        pair = f"{f.get('ai') or '?'} → {f.get('final')}"
        corrections[pair] = corrections.get(pair, 0) + 1
    return {
        "labels": len(feedback),
        "certs": len({f.get("cert") for f in feedback}),
        "ai_correct_pct": round(100 * (len(feedback) - len(fixed)) / len(feedback), 1) if feedback else None,
        "top_corrections": sorted(corrections.items(), key=lambda kv: -kv[1])[:20],
        "learned_codes": len(db.kv_get(matcher.LEARNED_KEY, {}) or {}),
        "sn_fixes": fuse.fix_summary(),
    }


@app.get("/api/certs/{cert_id}/draft-preview")
async def draft_preview(cert_id: str):
    """For a certificate made from a draft certificate: the exported document itself, as HTML."""
    cert = await asyncio.to_thread(_output_cert, cert_id)
    try:
        html = await asyncio.to_thread(draft_export.preview_html, cert_id, cert["data"])
    except Exception:
        log.exception("draft preview failed for %s", cert_id)
        html = None
    return {"html": html}


@app.get("/api/certs/{cert_id}/draft-changes")
async def draft_changes(cert_id: str):
    """For a certificate made from a draft certificate: what the export will change in the draft (the rest stays as drafted)."""
    cert = await asyncio.to_thread(_output_cert, cert_id)
    try:
        out = await asyncio.to_thread(draft_export.plan, cert_id, cert["data"])
    except Exception:
        log.exception("draft change plan failed for %s", cert_id)
        raise HTTPException(422, "Không đọc được chứng thư nháp đã lưu – xuất theo mẫu chuẩn")
    return out or {"base": None}


@app.post("/api/certs/{cert_id}/export")
async def export(cert_id: str):
    cert = await asyncio.to_thread(_output_cert, cert_id)
    content = None
    try:
        content = await asyncio.to_thread(draft_export.export, cert_id, cert["data"])
    except Exception:
        if draft_export.has_supplement(cert["data"]):
            log.exception("draft supplement export failed for %s", cert_id)
            raise HTTPException(422, "Không thể bổ sung vào bảng kết quả. Kiểm tra lại bản nháp Word.")
        log.exception("in-place draft export failed for %s, using the template", cert_id)
    if content is None:
        if draft_export.has_supplement(cert["data"]):
            raise HTTPException(422, "Không tìm thấy bản nháp Word. Tải lại bản nháp trước khi xuất.")
        content = await asyncio.to_thread(docgen.build_docx, cert["data"])
    now = db.now()
    db.execute("UPDATE certificates SET status='exported', exported_at=? WHERE id=?", (now, cert_id))
    try:
        matcher.learn_from_cert(cert_id, cert["data"])
        fuse.learn(cert_id, cert["data"], exported=True)
    except Exception:
        log.exception("learning from exported certificate failed")
    so = cert["data"].get("info", {}).get("so") or cert_id
    filename = f"Chung thu {re.sub(r'[^0-9A-Za-zÀ-ỹ._-]+', '_', so)}.docx"
    return Response(
        content,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


def _norm(text: str) -> str:
    return re.sub(r"[^0-9a-zà-ỹđ]", "", docgen.nfc(text).lower())


def enrich_from_catalog(item: dict, warnings=None) -> tuple[dict, str]:
    """Copy label-recognition hints from a matching catalog model; the request document stays the source of truth:
    the catalog only fills model/maker/country the document leaves blank, and says so in a warning."""
    model = _norm(item.get("model"))
    match = next((c for c in load_catalog() if model and model in (_norm(c.get("key")), _norm(c.get("model")))), None)
    known = {_norm(a.get("ten", "").lstrip("-+ ")): a for a in (match or {}).get("phu_kien", [])}
    for acc in item["phu_kien"]:
        doc = acc.pop("_doc", {})
        ref = known.get(_norm(acc["ten"].lstrip("-+ ")))
        if not ref:
            continue
        if ref.get("co_tem"):
            acc["co_tem"] = True
            acc["truong"] = ref.get("truong") or acc.get("truong") or ["model", "sn", "year", "maker", "country"]
            acc["nhan_dien"] = ref.get("nhan_dien", "")
            filled = []
            for field in ("model", "hang", "nuoc"):
                acc[field] = acc.get(field) or doc.get(field) or ""
                if not acc[field] and ref.get(field):
                    acc[field] = ref[field]
                    filled.append(field)
            if filled and warnings is not None:
                names = {"model": "model", "hang": "hãng", "nuoc": "nước"}
                warnings.append(f"“{acc['ten'].lstrip('-+ ')}”: file không ghi {', '.join(names[f] for f in filled)} – tạm lấy từ danh mục sản phẩm, kiểm tra lại.")
        elif "co_tem" in ref and not (acc.get("model") or doc.get("model")):
            acc["co_tem"] = False
    if not match:
        return item, ""
    item["nhan_dien"] = item.get("nhan_dien") or match.get("nhan_dien", "")
    if _norm(item.get("ten_hang")) == _norm(match.get("ten_hang")):
        item["ten_hang"] = match["ten_hang"]
    return item, match["key"]


# Background imports live on disk (<id>.json state + <id>.docx upload) so a web restart resumes them instead of losing them.
# Both are removed after IMPORT_JOB_TTL by _prune_imports() at startup and on each new import. A running job names its
# owner instance, which writes a heartbeat (and the progress, for polls answered by the other instance); the lease holder
# restarts jobs whose owner released them, died or went silent (adopt_imports).
IMPORT_DIR = config.DATA_DIR / "import_jobs"
IMPORT_JOB_TTL = 86400
import_tasks: dict[str, asyncio.Task] = {}
import_progress: dict[str, tuple[float, int]] = {}


def _job_load(job_id: str) -> Optional[dict]:
    try:
        return json.loads((IMPORT_DIR / f"{job_id}.json").read_text())
    except (OSError, ValueError):
        return None


def _job_save(job_id: str, job: dict) -> None:
    tmp = IMPORT_DIR / f"{job_id}.json.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(job, ensure_ascii=False))
    tmp.replace(IMPORT_DIR / f"{job_id}.json")


def _start_import(job_id: str, data: bytes, filename: Optional[str], cert_id: Optional[str] = None, compare: bool = False) -> None:
    async def run():
        try:
            tick = lambda f, a: import_progress.__setitem__(job_id, (f, a))  # noqa: E731
            outcome = {"status": "done", "result": await _import_file(data, filename, tick, cert_id=cert_id, compare=compare)}
        except HTTPException as exc:
            outcome = {"status": "error", "code": exc.status_code, "detail": exc.detail}
        except asyncio.CancelledError:
            raise  # shutdown: stays "running" on disk and resumes at the next start
        except Exception:
            log.exception("import job %s failed", job_id)
            outcome = {"status": "error", "code": 500, "detail": "Lỗi không xác định khi import"}
        # the upload stays for IMPORT_JOB_TTL so a wrong reading can be replayed and debugged
        _job_save(job_id, {**(_job_load(job_id) or {}), **outcome, "finished": time.time()})

    task = import_tasks[job_id] = asyncio.create_task(run())
    task.add_done_callback(lambda _t: (import_tasks.pop(job_id, None), import_progress.pop(job_id, None)))


def _prune_imports() -> None:
    IMPORT_DIR.mkdir(exist_ok=True)
    now = time.time()
    for state in IMPORT_DIR.glob("*.json"):
        if now - (_job_load(state.stem) or {}).get("at", 0) > IMPORT_JOB_TTL and state.stem not in import_tasks:
            state.unlink(missing_ok=True)
            (IMPORT_DIR / f"{state.stem}.docx").unlink(missing_ok=True)


IMPORT_BEAT_STALE = 60


def _beat_imports() -> None:
    for job_id in list(import_tasks):
        job = _job_load(job_id)
        if job and job.get("status") == "running" and job.get("owner") == INSTANCE:
            fraction, attempt = import_progress.get(job_id, (0.0, 1))
            _job_save(job_id, {**job, "beat": time.time(), "progress": round(fraction, 2), "attempt": attempt})


def adopt_imports() -> None:
    """Lease holder only (so a job is never adopted twice): restart running jobs nobody runs any more."""
    if not IMPORT_DIR.exists():
        return
    for state in IMPORT_DIR.glob("*.json"):
        job_id = state.stem
        job = _job_load(job_id) or {}
        if job_id in import_tasks or job.get("status") != "running":
            continue
        owner = job.get("owner")
        if owner and _alive(owner) and time.time() - job.get("beat", 0) < IMPORT_BEAT_STALE:
            continue
        upload = IMPORT_DIR / f"{job_id}.docx"
        if upload.exists():
            log.info("resuming import %s (%s)%s", job_id, job.get("filename"), f", left by {owner}" if owner else "")
            _job_save(job_id, {**job, "owner": INSTANCE, "beat": time.time()})
            _start_import(job_id, upload.read_bytes(), job.get("filename"), job.get("cert"), bool(job.get("compare")))
        else:
            _job_save(job_id, {**job, "status": "error", "code": 410, "detail": "Mất file tạm khi server khởi động lại – import lại file"})


@app.post("/api/certs/{cert_id}/import")
async def import_request(cert_id: str, file: UploadFile = File(...), background: bool = False, compare: bool = False):
    """background=1: answer at once with a job id (long files take minutes; proxies cut requests at ~100 s).
    The file may be an inspection request (read by the AI) or a draft certificate (read as is, no AI): result["kind"].
    compare=1: also compare it with the certificate's groups of the other kind (request ↔ draft) -> result["review"]."""
    get_cert(cert_id)
    name = (file.filename or "").lower()
    if not name.endswith((".docx", ".doc")):
        raise HTTPException(415, "Chỉ hỗ trợ file Word .docx hoặc .doc")
    data = await _read_limited(file)
    if not background:
        return await _import_file(data, file.filename, cert_id=cert_id, compare=compare)
    job_id = uuid.uuid4().hex[:12]
    _prune_imports()
    (IMPORT_DIR / f"{job_id}.docx").write_bytes(data)
    _job_save(job_id, {"status": "running", "at": time.time(), "cert": cert_id, "filename": file.filename, "compare": compare,
                       "owner": INSTANCE, "beat": time.time()})
    _start_import(job_id, data, file.filename, cert_id, compare)
    return {"job": job_id}


async def _as_docx(data: bytes, filename: Optional[str]) -> bytes:
    if data.startswith(b"PK"):
        return data
    try:
        return await asyncio.to_thread(request_import.doc_to_docx, data)
    except Exception:
        log.exception("doc conversion failed for %s", filename)
        raise HTTPException(422, "Không đọc được file .doc này – thử mở bằng Word và lưu lại thành .docx")


def _configuration_hint(filename: str, text: str) -> bool:
    """Only recommend the STT picker for clear technical tables, not requests listing a configuration."""
    head = docgen.nfc(text[:4000]).casefold()
    if re.search(r"(?:yêu cầu|đề nghị)\s+giám định", head):
        return False
    name = docgen.nfc(filename or "").casefold().replace("_", " ")
    if re.search(r"\b(?:đukt|dukt|đưkt|cấu hình|cau hinh|đáp ứng kỹ thuật)\b", name):
        return True
    return bool(re.search(r"\bbảng\s+(?:chào\s+)?đáp ứng\s+(?:yêu cầu\s+)?kỹ thuật\b", head)
                or (re.search(r"\bhsmt\b", head) and re.search(r"\b(?:hsdt|đáp ứng|chào thầu)\b", head)))


@app.post("/api/certs/{cert_id}/detect")
async def detect_files(cert_id: str, files: list[UploadFile] = File(...)):
    """Kind of each uploaded Word file (request / draft certificate) without the AI, the request ↔ draft pairs of the batch
    by content, and how well each file matches the open certificate's devices (to offer comparing with it)."""
    cert = get_cert(cert_id)
    out, texts, drafts = [], {}, {}
    for i, file in enumerate(files[:20]):
        entry = {"name": file.filename, "kind": "request"}
        try:
            data = await _as_docx(await _read_limited(file), file.filename)
            entry["kind"] = (await asyncio.to_thread(cert_import.detect, data))["kind"]
            texts[i] = "\n".join(await asyncio.to_thread(cert_import.text_lines, data))
            if entry["kind"] == "draft":
                drafts[i] = await asyncio.to_thread(cert_import.parse, data)
                entry.update(so=drafts[i]["info"].get("so", ""), don_vi=drafts[i]["info"].get("don_vi", ""), groups=len(drafts[i]["groups"]))
            elif _configuration_hint(file.filename, texts[i]):
                entry["configuration"] = True
        except HTTPException as exc:
            entry["error"] = exc.detail
        except Exception:
            log.exception("detect failed for %s", file.filename)
            entry["error"] = "Không đọc được file"
        out.append(entry)
    req = [i for i, e in enumerate(out) if e["kind"] == "request" and i in texts]
    dra = list(drafts)
    scores = [[cert_import.pair_score(texts[r], drafts[d]) for d in dra] for r in req]
    plan = cert_import.plan_pairs(scores)
    pairs = [{"request": req[p["request"]], "draft": dra[p["draft"]], "score": p["score"]} for p in plan["pairs"]]
    groups = cert["data"].get("groups") or []
    have_draft = [g for g in groups if (g.get("source") or {}).get("kind") == "draft"]
    have_request = [g for g in groups if g.get("source", {}).get("file") and (g.get("source") or {}).get("kind") != "draft"]
    for i, e in enumerate(out):
        if e["kind"] == "draft" and i in drafts and have_request:
            e["cert_score"] = cert_import.pair_score(cert_import.cert_text(have_request), drafts[i])
            e["cert_kind"] = "request"
        elif e["kind"] == "draft" and i in drafts and have_draft:
            e["cert_score"] = cert_import.pair_score(cert_import.cert_text(have_draft), drafts[i])
            e["cert_kind"] = "draft"
        elif e["kind"] == "request" and i in texts and have_draft:
            e["cert_score"] = cert_import.pair_score(texts[i], {"groups": have_draft})
    return {"files": out, "pairs": pairs, "ambiguous": plan["ambiguous"], "scores": scores, "requests": req, "drafts": dra,
            "cert": {"draft": len(have_draft), "request": len(have_request)}}


@app.get("/api/import-jobs/{job_id}")
async def import_job(job_id: str):
    job = _job_load(job_id) if re.fullmatch(r"[0-9a-f]{12}", job_id) else None
    if not job:
        raise HTTPException(404, "Không tìm thấy lượt import – import lại file")
    out = {"status": job["status"], "elapsed": round(time.time() - job["at"])}
    if job["status"] == "running":
        fraction, attempt = import_progress.get(job_id) or (job.get("progress", 0.0), job.get("attempt", 1))
        out.update(progress=round(fraction, 2), attempt=attempt)
    elif job["status"] == "done":
        out["result"] = job["result"]
    else:
        out.update(code=job["code"], detail=job["detail"])
    return out


def _catalog_hints(item: dict) -> str:
    """Draft rows keep the draft's own data; a matching catalog model only adds its label-recognition hint."""
    model = _norm(item.get("model") or item.get("ky_ma_hieu"))
    match = next((c for c in load_catalog() if model and model in (_norm(c.get("key")), _norm(c.get("model")))), None)
    if not match:
        return ""
    item["nhan_dien"] = item.get("nhan_dien") or match.get("nhan_dien", "")
    return match["key"]


async def _import_draft(data: bytes, filename: Optional[str], cert_id: Optional[str] = None) -> dict:
    try:
        parsed = await asyncio.to_thread(cert_import.parse, data)
    except ValueError as exc:
        raise HTTPException(422, f"Không đọc được chứng thư nháp này ({exc})")
    except Exception:
        log.exception("draft parse failed for %s", filename)
        raise HTTPException(422, "Không đọc được chứng thư nháp này")
    lines = await asyncio.to_thread(cert_import.text_lines, data)
    doc_id = await asyncio.to_thread(cert_import.save_doc, "draft", filename or "", lines, parsed=parsed)
    if cert_id:
        # the draft is the document the export patches (draft_export); kept like the certificate data, no images
        await asyncio.to_thread(draft_export.save_base, cert_id, doc_id, data)
    groups = []
    for j, g in enumerate(parsed["groups"]):
        for acc in g["item"]["phu_kien"]:
            acc["dk"] = acc["key"]
        groups.append({**g, "draft_index": j, "catalog_key": _catalog_hints(g["item"])})
    return {"filename": filename, "kind": "draft", "doc": doc_id, "info": parsed["info"], "groups": groups, "warnings": parsed["warnings"]}


async def _import_file(data: bytes, filename: Optional[str], progress=None, cert_id: Optional[str] = None, compare: bool = False) -> dict:
    data = await _as_docx(data, filename)
    if (await asyncio.to_thread(cert_import.detect, data))["kind"] == "draft":
        result = await _import_draft(data, filename, cert_id)
    else:
        result = await _import_request(data, filename, progress)
    if compare and cert_id and result["kind"] == "draft":
        try:
            remap = await asyncio.to_thread(_remap, cert_id, result)
        except Exception:
            log.exception("matching the new draft with the certificate failed for %s", filename)
            remap = None
        if remap is not None:
            result["remap"] = remap
    if compare and cert_id:
        try:
            review = await asyncio.to_thread(_review, cert_id, result)
        except Exception:
            log.exception("request/draft comparison failed for %s", filename)
            review = None
        if review:
            result["review"] = review
    return result


def _cert_side(cert_id: str, kind: str):
    """The certificate's groups of one kind as compare() input (request groups as the AI first read them: ai0), the
    stored file record behind them when they come from one file, and the cert group ids in the same order."""
    data = get_cert(cert_id)["data"]
    groups = [g for g in data.get("groups") or [] if g.get("source", {}).get("file")
              and ((g.get("source") or {}).get("kind") == "draft") == (kind == "draft")]
    if not groups:
        return None, None, []
    docs = {(g.get("source") or {}).get("doc") for g in groups}
    record = cert_import.load_doc(next(iter(docs))) if len(docs) == 1 else None
    if not record or record.get("kind") != kind:
        record = {"filename": ", ".join(sorted({g["source"]["file"] for g in groups}))}
    if kind == "draft":
        side = {"info": data.get("info") or {}, "groups": groups}
    else:
        side = {"info": {"don_vi": (record.get("extract") or {}).get("don_vi_yeu_cau", "")},
                "groups": [{"stt": (g.get("source") or {}).get("stt", ""), **(g.get("ai0") or {"units": g.get("units"), "item": g.get("item")})}
                           for g in groups]}
        stored = record.get("groups") or []
        # the stored reading still has the accessory model / manufacturer / country the AI read for unlabelled parts (ai0 lost them)
        if len(stored) == len(groups) and all(str(a.get("stt", "")) == str(b["stt"]) for a, b in zip(stored, side["groups"])):
            side["groups"] = stored
    return side, record, [g["id"] for g in groups]


def _remap(cert_id: str, result: dict) -> Optional[list]:
    """A newer version of the certificate's draft: which new row is which current row (to keep their photos)."""
    side, _record, ids = _cert_side(cert_id, "draft")
    if side is None:
        return None
    out = cert_import.compare(side, {"info": result["info"], "groups": result["groups"]})
    for entry in out["map"]:
        entry["group_id"] = ids[entry["request"]] if entry["request"] < len(ids) else None
    return out["map"]


def _review(cert_id: str, result: dict) -> Optional[dict]:
    """Compare a freshly read file with the certificate's file of the other kind; the draft is the truth. Saves the pair."""
    new_kind = result.get("kind") or "request"
    other = "request" if new_kind == "draft" else "draft"
    side, record, ids = _cert_side(cert_id, other)
    if side is None:
        return None
    mine = cert_import.load_doc(result.get("doc")) or {"filename": result.get("filename")}
    if new_kind == "draft":
        request, draft = side, {"info": result["info"], "groups": result["groups"]}
        text = "\n".join(record.get("lines") or []) if record and record.get("lines") else None
        req_rec, draft_rec = record, mine
    else:
        request = {"info": {"don_vi": result["info"].get("don_vi", "")}, "groups": mine.get("groups") or result["groups"]}
        draft = side
        text = "\n".join(mine.get("lines") or []) or None
        req_rec, draft_rec = mine, record
    out = cert_import.compare(request, draft, request_text=text)
    pair_id = cert_import.save_pair(cert_id, req_rec, draft_rec, out)
    for entry in out["map"]:
        if new_kind == "draft":
            entry["group_id"] = ids[entry["request"]] if entry["request"] < len(ids) else None
        else:
            entry["group_id"] = ids[entry["draft"]] if entry["draft"] < len(ids) else None
    return {"pair": pair_id, "at": time.time(), "request_file": (req_rec or {}).get("filename", ""), "draft_file": (draft_rec or {}).get("filename", ""),
            "new": new_kind, "diffs": out["diffs"], "summary": out["summary"], "map": out["map"]}


async def _import_request(data: bytes, filename: Optional[str], progress=None) -> dict:
    tee = cert_import.Recorder()
    try:
        async with httpx.AsyncClient(timeout=900, transport=tee) as client:
            result = await request_import.extract(data, client=client, progress=progress)
    except httpx.HTTPError:
        log.exception("import: AI unreachable")
        raise HTTPException(503, "AI đang khởi động, thử lại sau ít phút")
    except Exception as exc:
        log.exception("import failed")
        raise HTTPException(422, f"Không trích xuất được nội dung file này ({exc})" if isinstance(exc, ValueError) else "Không trích xuất được nội dung file này")
    groups, ai_groups = [], []
    warnings = result.setdefault("canh_bao", [])
    for group in result.get("danh_muc", []):
        ai_groups.append({"stt": group.get("stt", ""), "units": max(1, group.get("so_luong") or 1), "item": request_import.to_item(group)})
        item, catalog_key = enrich_from_catalog(request_import.to_item(group), warnings)
        for acc in item["phu_kien"]:
            if request_import.is_main_body(acc, group):
                acc["co_tem"] = False
        groups.append({
            "stt": group.get("stt", ""),
            "units": max(1, group.get("so_luong") or 1),
            "item": item,
            "catalog_key": catalog_key,
        })
    try:
        lines = await asyncio.to_thread(cert_import.text_lines, data)
        doc_id = await asyncio.to_thread(cert_import.save_doc, "request", filename or "", lines, raw=tee.answer(), extract=result, groups=ai_groups)
    except Exception:
        log.exception("saving the request record failed for %s", filename)
        doc_id = None
    return {
        "filename": filename,
        "kind": "request",
        "doc": doc_id,
        "info": {"so": result.get("so_chung_thu", ""), "don_vi": result.get("don_vi_yeu_cau", ""), "ngay": result.get("ngay", "")},
        "groups": groups,
        "warnings": warnings,
    }


# ---------- routes: images ----------

@app.get("/api/certs/{cert_id}/images")
async def list_images(cert_id: str, since: Optional[float] = None):
    """Without `since`: the full list (unchanged legacy shape). With `since` (the `now` of the previous reply, 0 at first):
    only rows changed since then plus ids deleted since then, with ai.text left out (GET /api/images/{id} has it)."""
    await asyncio.to_thread(pool.refresh, cert_id)
    if since is None:
        return [db.image_to_dict(r) for r in db.query("SELECT * FROM images WHERE cert_id=? ORDER BY created_at", (cert_id,))]
    now = db.db_now()
    full = since <= 0 or since < now - TOMBSTONE_DAYS * 86400 + 3600
    rows = db.query("SELECT * FROM images WHERE cert_id=? AND updated_at >= ? ORDER BY created_at", (cert_id, 0 if full else since))
    deleted = [] if full else [r["id"] for r in db.query("SELECT id FROM deleted_images WHERE cert_id=? AND deleted_at >= ?", (cert_id, since))]
    changed = bool(full or rows or deleted)
    ordered_ids = []
    seq = await asyncio.to_thread(_sequence, cert_id, ordered_ids) if changed else None
    return {"images": [db.image_to_dict(r, lite=True) for r in rows], "deleted": deleted, "full": full, "now": now,
            "seq": seq, "shot_order": ordered_ids if changed else None}


def _units(group: dict) -> int:
    try:
        return max(0, int(group.get("units") or 0))
    except (TypeError, ValueError):
        return 0


def _sequence(cert_id: str, ordered_ids: Optional[list] = None) -> dict:
    """Shooting-order placement per group (app.sequence) and the fused serials of its repeated shots (app.fuse), recomputed
    from all of the cert's photos on every change."""
    cert = db.query_one("SELECT data FROM certificates WHERE id=?", (cert_id,))
    if not cert:
        return {}
    imgs = [db.image_to_dict(r) for r in db.query(
        "SELECT * FROM images WHERE cert_id=? AND purged=0 ORDER BY created_at, id", (cert_id,))]
    if ordered_ids is not None:
        ordered_ids.extend(i["id"] for i in sequence.order(imgs))
    out = {}
    learned = fuse.patterns()
    for group in json.loads(cert["data"]).get("groups") or []:
        mine = [i for i in imgs if i["group_id"] == group.get("id")]
        if mine and group.get("item"):
            proof = label_evidence.inspect_photos(group["item"], mine)
            mine = list(label_evidence.for_placement(mine, proof))
            out[group["id"]] = sequence.resolve(mine, group["item"])
            out[group["id"]]["proof"] = proof
            fused = fuse.resolve(mine, group["item"], out[group["id"]]["kinds"], learned, _units(group))
            if fused:
                out[group["id"]]["fuse"] = fused
    return out


@app.post("/api/certs/{cert_id}/pool/assign")
async def assign_pool(cert_id: str, payload: dict):
    """Place cert-level pool photos: group_id = a group, "-" = belongs to no group, null = let the AI evidence decide."""
    cert = get_cert(cert_id)
    ids = [i for i in payload.get("ids", []) if isinstance(i, str)][:2000]
    group = payload.get("group_id")
    if group not in (None, pool.SKIP):
        find_group(cert["data"], str(group))
    return {"updated": pool.set_user(cert_id, ids, group) if ids else 0}


@app.get("/api/images/{image_id}")
async def read_image(image_id: str):
    row = db.query_one("SELECT * FROM images WHERE id=?", (image_id,))
    if not row:
        raise HTTPException(404, "Không tìm thấy ảnh")
    return db.image_to_dict(row)


@app.post("/api/certs/{cert_id}/images/check")
async def check_images(cert_id: str, payload: dict):
    hashes = [h for h in payload.get("hashes", []) if isinstance(h, str)][:500]
    if not hashes:
        return {}
    marks = ",".join("?" * len(hashes))
    rows = db.query(f"SELECT * FROM images WHERE cert_id=? AND sha256 IN ({marks})", (cert_id, *hashes))
    return {r["sha256"]: db.image_to_dict(r) for r in rows}


async def _read_limited(upload: UploadFile) -> bytes:
    data = await upload.read(config.MAX_UPLOAD_MB * 1024 * 1024 + 1)
    if len(data) > config.MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(413, f"Ảnh vượt quá {config.MAX_UPLOAD_MB} MB")
    return data


@app.post("/api/certs/{cert_id}/images")
async def upload_image(
    cert_id: str,
    file: UploadFile = File(...),
    group_id: str = Form(...),
    unit: int = Form(...),
    sha256: str = Form(...),
    filename: str = Form(""),
    original_size: int = Form(0),
    last_modified: float = Form(0),
    exif_time: float = Form(0),
    is_original: int = Form(0),
    pool_path: str = Form(""),
    pool_seq: float = Form(0),
):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", group_id) or not -1 <= unit < 1000:
        raise HTTPException(400, "Tham số không hợp lệ")
    cert = get_cert(cert_id)
    if group_id != pool.POOL:
        find_group(cert["data"], group_id)
    data = await _read_limited(file)
    # the client's sha256 is of the file it picked (the upload may be a recompressed copy), so it is only a dedup key:
    # a duplicate needs the same received bytes, or a legacy row (no content_sha) with the same key
    content_sha = await asyncio.to_thread(lambda: hashlib.sha256(data).hexdigest())
    sha256 = sha256.strip().lower()
    if is_original or not re.fullmatch(r"[0-9a-f]{64}", sha256):
        sha256 = content_sha
    rows = db.query("SELECT * FROM images WHERE cert_id=? AND (content_sha=? OR sha256 IN (?, ?))", (cert_id, content_sha, sha256, content_sha))
    same = next((r for r in rows if r["content_sha"] == content_sha or (r["content_sha"] is None and r["sha256"] in (sha256, content_sha))), None)
    if same:
        return {**db.image_to_dict(same), "duplicate": True}
    if any(r["sha256"] == sha256 for r in rows):
        log.warning("upload to %s claims the sha256 of a different image; storing it under its own hash", cert_id)
        sha256 = content_sha

    try:
        async with normalize_slots:
            main_jpeg, thumb_jpeg, taken_at = await asyncio.to_thread(images.normalize, data)
    except images.ImageTooLarge:
        raise HTTPException(413, f"Ảnh có độ phân giải quá lớn (tối đa {config.MAX_PIXELS // 1_000_000} megapixel) – hãy giảm kích thước ảnh rồi tải lại")
    except images.HeicUnsupported:
        raise HTTPException(415, "Máy chủ chưa hỗ trợ ảnh HEIC/HEIF – hãy chuyển ảnh sang JPEG (hoặc chỉnh iPhone chụp ở chế độ “Tương thích nhất”) rồi tải lại")
    except Exception:
        raise HTTPException(415, "Không đọc được định dạng ảnh")

    image_id = uuid.uuid4().hex[:16]
    folder = "chung" if unit < 0 else f"may-{unit + 1}"
    prefix = f"certificates/{cert_id}/{group_id}/{folder}/{image_id}"
    await asyncio.to_thread(storage.put, f"{prefix}.jpg", main_jpeg)
    await asyncio.to_thread(storage.put, f"{prefix}_thumb.jpg", thumb_jpeg)
    original_key = None
    if is_original and config.IMAGE_STORE != "none":
        suffix = (Path(filename or file.filename or "").suffix or ".jpg").lower()
        original_key = f"{prefix}_original{suffix if suffix in ORIGINAL_SUFFIXES else '.bin'}"
        await asyncio.to_thread(storage.put, original_key, data)
    # the browser recompresses before upload (EXIF lost), so it sends the capture time it read from the picked file
    taken_src = "exif" if taken_at or exif_time > 0 else "file" if last_modified else None
    taken_at = taken_at or (exif_time if exif_time > 0 else None) or (last_modified / 1000 if last_modified else None)
    try:
        db.execute(
            """INSERT INTO images(id, cert_id, group_id, unit, sha256, content_sha, filename, key_main, key_thumb, key_original,
                                  original_size, taken_at, taken_src, status, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?, 'pending', ?)""",
            (image_id, cert_id, "" if group_id == pool.POOL else group_id, unit, sha256, content_sha, filename or file.filename, f"{prefix}.jpg",
             f"{prefix}_thumb.jpg", original_key, original_size or len(data), taken_at, taken_src, db.now()),
        )
        if group_id == pool.POOL:
            db.execute("UPDATE images SET pool_group='', pool_path=?, pool_seq=? WHERE id=?",
                       (pool_path[:300], pool_seq or None, image_id))
    except sqlite3.IntegrityError:
        for key in (f"{prefix}.jpg", f"{prefix}_thumb.jpg", original_key):
            if key:
                storage.delete(key)
        existing = db.query_one("SELECT * FROM images WHERE cert_id=? AND sha256=?", (cert_id, sha256))
        if not existing:
            raise HTTPException(404, "Không tìm thấy chứng thư")
        return {**db.image_to_dict(existing), "duplicate": True}
    enqueue(image_id)
    return db.image_to_dict(db.query_one("SELECT * FROM images WHERE id=?", (image_id,)))


@app.put("/api/images/{image_id}/original")
async def upload_original(image_id: str, file: UploadFile = File(...)):
    row = db.query_one("SELECT * FROM images WHERE id=?", (image_id,))
    if not row or row["purged"]:
        raise HTTPException(404, "Không tìm thấy ảnh")
    if config.IMAGE_STORE == "none":
        return db.image_to_dict(row)
    suffix = (Path(file.filename or "").suffix or ".jpg").lower()
    if suffix not in ORIGINAL_SUFFIXES:
        suffix = ".bin"
    key = row["key_thumb"].replace("_thumb.jpg", f"_original{suffix}")
    await asyncio.to_thread(storage.put_file, key, file.file)
    taken_at = row["taken_at"]
    exif_time = await asyncio.to_thread(images.capture_time, storage.open_path(key))
    db.execute("UPDATE images SET key_original=?, taken_at=?, taken_src=? WHERE id=?",
               (key, exif_time or taken_at, "exif" if exif_time else row["taken_src"], image_id))
    return db.image_to_dict(db.query_one("SELECT * FROM images WHERE id=?", (image_id,)))


@app.post("/api/learn")
async def learn_label(payload: dict):
    name = str(payload.get("name") or "").strip()[:200]
    ids = [i for i in payload.get("image_ids", []) if isinstance(i, str)][:50]
    learned = 0
    for image_id in ids:
        row = db.query_one("SELECT ai FROM images WHERE id=?", (image_id,))
        if row and row["ai"]:
            matcher.learn(json.loads(row["ai"]), name)
            learned += 1
    return {"learned": learned}


@app.post("/api/images/{image_id}/retry")
async def retry_image(image_id: str):
    row = db.query_one("SELECT * FROM images WHERE id=?", (image_id,))
    if not row or row["purged"]:
        raise HTTPException(404, "Không tìm thấy ảnh")
    if not row["key_main"]:
        # no-storage mode dropped the working copy after the AI read it: nothing to re-read, keep the current result
        return {**db.image_to_dict(row), "skipped": "no_original"}
    db.execute("UPDATE images SET status='pending', error=NULL, attempt=attempt+1 WHERE id=?", (image_id,))
    cancel_inflight([image_id])
    if row["status"] != "pending":
        enqueue(image_id)
    return db.image_to_dict(db.query_one("SELECT * FROM images WHERE id=?", (image_id,)))


@app.post("/api/certs/{cert_id}/images/delete")
async def delete_images(cert_id: str, payload: dict):
    ids = [i for i in payload.get("ids", []) if isinstance(i, str)][:2000]
    if not ids:
        return {"deleted": 0}
    marks = ",".join("?" * len(ids))
    rows = db.query(f"SELECT * FROM images WHERE cert_id=? AND id IN ({marks})", (cert_id, *ids))

    def remove_files():
        for row in rows:
            for key in (row["key_main"], row["key_thumb"], row["key_original"]):
                storage.delete(key)

    db.execute(f"DELETE FROM images WHERE cert_id=? AND id IN ({marks})", (cert_id, *ids))
    cancel_inflight(ids)
    await asyncio.to_thread(remove_files)
    return {"deleted": len(rows)}


@app.delete("/api/images/{image_id}")
async def delete_image(image_id: str):
    row = db.query_one("SELECT * FROM images WHERE id=?", (image_id,))
    if not row:
        raise HTTPException(404, "Không tìm thấy ảnh")
    db.execute("DELETE FROM images WHERE id=?", (image_id,))
    cancel_inflight([image_id])
    for key in (row["key_main"], row["key_thumb"], row["key_original"]):
        storage.delete(key)
    return {"ok": True}


@app.get("/files/{image_id}/{variant}")
async def image_file(image_id: str, variant: str):
    row = db.query_one("SELECT * FROM images WHERE id=?", (image_id,))
    column = {"main": "key_main", "thumb": "key_thumb", "original": "key_original"}.get(variant)
    if row and column == "key_main" and not row["key_main"]:
        column = "key_thumb"
    if not row or not column or not row[column] or row["purged"]:
        raise HTTPException(404, "Ảnh không còn")
    path = storage.open_path(row[column])
    if not path.exists():
        raise HTTPException(404, "Ảnh không còn")
    headers = {"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"}
    media_type = ORIGINAL_SUFFIXES.get(path.suffix.lower(), "application/octet-stream") if variant == "original" else "image/jpeg"
    return FileResponse(path, headers=headers, media_type=media_type)


app.include_router(astra_router)
app.include_router(cfg_router)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
