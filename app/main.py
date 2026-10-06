import asyncio
import hashlib
import hmac
import json
import logging
import re
import sqlite3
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

from . import config, db, docgen, images, matcher, vision, verify
from .storage import storage

log = logging.getLogger("gskt")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

STATIC_DIR = config.BASE_DIR / "static"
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
        queue.put_nowait(image_id)
        return
    n = tries[(image_id, attempt)] = tries.get((image_id, attempt), 0) + 1
    if n > config.VISION_RETRIES:
        log.warning("vision gave up on %s after %d tries (%s)", image_id, n, name)
        _set_error(image_id, attempt, f"AI quá tải, chưa đọc được sau {n} lần thử ({name}) – bấm “Cho AI đọc lại” sau ít phút")
        return
    delay = config.VISION_RETRY_BASE * 2 ** (n - 1)
    log.warning("vision %s for %s, retry %d/%d in %.0fs", name, image_id, n, config.VISION_RETRIES, delay)
    if db.execute("UPDATE images SET status='pending' WHERE id=? AND attempt=?", (image_id, attempt)):
        asyncio.get_running_loop().call_later(delay, queue.put_nowait, image_id)


async def analyze_image(image_id: str, client: httpx.AsyncClient) -> None:
    row = db.query_one("SELECT * FROM images WHERE id=?", (image_id,))
    if not row or row["purged"] or row["status"] not in ("pending", "analyzing"):
        return
    attempt = row["attempt"]
    cert = db.query_one("SELECT data FROM certificates WHERE id=?", (row["cert_id"],))
    group = next((g for g in json.loads(cert["data"])["groups"] if g["id"] == row["group_id"]), None) if cert else None
    if not group:
        return _set_error(image_id, attempt, "Danh mục đã bị xoá")
    if not row["key_main"]:
        return _set_error(image_id, attempt, "Ảnh đã xoá sau khi AI đọc, upload lại để đọc lại")
    item = group.get("item") or {}
    owned = None
    try:
        async with gate.slot():
            # re-read inside the slot: the image may have been retried, finished or deleted while this waited
            row = db.query_one("SELECT * FROM images WHERE id=?", (image_id,))
            if not row or row["purged"] or row["status"] not in ("pending", "analyzing") or not row["key_main"]:
                raise Discarded()
            attempt = row["attempt"]
            if (image_id, attempt) in active:
                raise Discarded()
            owned = (image_id, attempt)
            active.add(owned)
            db.execute("UPDATE images SET status='analyzing' WHERE id=? AND attempt=?", (image_id, attempt))
            jpeg = await asyncio.to_thread(storage.read, row["key_main"])
            result = await _cancellable(image_id, vision.analyze(jpeg, item, client))
    except BaseException as exc:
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
    task = asyncio.ensure_future(_finish(image_id, attempt, result, item, jpeg, row["key_main"], client))
    finishing.add(task)
    task.add_done_callback(finishing.discard)


async def _finish(image_id: str, attempt: int, result: dict, item: dict, jpeg: bytes, key_main: str, client) -> None:
    """OCR grounding and label matching (incl. throttled web lookups) run outside the vision slots."""
    try:
        try:
            result = await _cancellable(image_id, verify.ground(result, jpeg))
            result = await _cancellable(image_id, matcher.refine(result, item, client, gate.slot))
        except Discarded:
            return
        except Exception:
            log.exception("grounding/matching failed for %s, keeping the plain AI result", image_id)
        drop_main = config.IMAGE_STORE == "none"
        updated = db.execute(
            "UPDATE images SET status='done', ai=?, error=NULL" + (", key_main=NULL" if drop_main else "") + " WHERE id=? AND attempt=?",
            (json.dumps(result, ensure_ascii=False), image_id, attempt),
        )
        tries.pop((image_id, attempt), None)
        if updated and drop_main:
            await asyncio.to_thread(storage.delete, key_main)
    finally:
        active.discard((image_id, attempt))


async def vision_worker(client: httpx.AsyncClient) -> None:
    while True:
        image_id = await queue.get()
        try:
            await analyze_image(image_id, client)
        except Exception:
            log.exception("vision worker failed for %s", image_id)
        finally:
            queue.task_done()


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


async def retention_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(purge_expired)
        except Exception:
            log.exception("retention job failed")
        await asyncio.sleep(6 * 3600)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global gate, normalize_slots
    load_catalog()
    if not images.HEIC:
        log.error("HEIC/HEIF uploads are DISABLED: pillow-heif is missing (pip install pillow-heif)")
    gate = VisionGate(config.VISION_CONCURRENCY)
    normalize_slots = asyncio.Semaphore(config.NORMALIZE_CONCURRENCY)
    for row in db.query("SELECT id FROM images WHERE status IN ('pending', 'analyzing') AND purged=0"):
        queue.put_nowait(row["id"])
    client = httpx.AsyncClient(timeout=config.VISION_TIMEOUT)
    tasks = [asyncio.create_task(vision_worker(client)) for _ in range(config.VISION_CONCURRENCY)]
    tasks.append(asyncio.create_task(retention_loop()))
    yield
    for task in tasks + list(finishing):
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
async def logout():
    response = JSONResponse({"ok": True})
    response.delete_cookie(COOKIE)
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
            "ui": ui_version(), "heic": images.HEIC, "vision_concurrency": gate.limit if gate else None}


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
    get_cert(cert_id)
    db.execute("UPDATE certificates SET data=?, updated_at=? WHERE id=?", (json.dumps(data, ensure_ascii=False), db.now(), cert_id))
    return {"ok": True, "updated_at": db.now()}


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
