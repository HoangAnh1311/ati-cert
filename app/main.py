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

from . import config, db, docgen, fuse, images, matcher, request_import, sequence, vision, verify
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
            result = await _cancellable(image_id, verify.ground(result, jpeg, verify.known_codes(item)))
            result = await _cancellable(image_id, matcher.refine(result, item, client, gate.slot))
            result = await _cancellable(image_id, _second_look(image_id, result, jpeg, client))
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


async def _second_look(image_id: str, result: dict, jpeg: bytes, client) -> dict:
    """One focused re-read of this photo while its JPEG is still at hand, when its label's serial stays look-alike
    ambiguous over the group's shots (app.fuse); stored as ai["reread"], it settles or keeps the doubt."""
    row = db.query_one("SELECT cert_id, group_id FROM images WHERE id=?", (image_id,))
    cert = row and db.query_one("SELECT data FROM certificates WHERE id=?", (row["cert_id"],))
    group = next((g for g in json.loads(cert["data"]).get("groups") or [] if g["id"] == row["group_id"]), None) if cert else None
    if not group or not group.get("item") or not result.get("sn") or result.get("sn_list"):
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
    resume_imports()
    yield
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
            "ui": ui_version(), "heic": images.HEIC, "vision_concurrency": gate.limit if gate else None, "imports": len(import_tasks)}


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
    cancel_inflight(ids)
    await asyncio.to_thread(storage.delete_prefix, f"certificates/{cert_id}")
    return {"ok": True}


@app.get("/api/certs/{cert_id}/preview")
async def preview(cert_id: str):
    return docgen.build_preview(get_cert(cert_id)["data"])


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


@app.post("/api/certs/{cert_id}/export")
async def export(cert_id: str):
    cert = get_cert(cert_id)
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
# Both are removed after IMPORT_JOB_TTL by resume_imports() at startup and on each new import.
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
    tmp = IMPORT_DIR / f"{job_id}.json.tmp"
    tmp.write_text(json.dumps(job, ensure_ascii=False))
    tmp.replace(IMPORT_DIR / f"{job_id}.json")


def _start_import(job_id: str, data: bytes, filename: Optional[str]) -> None:
    async def run():
        try:
            outcome = {"status": "done", "result": await _import_file(data, filename, lambda f, a: import_progress.__setitem__(job_id, (f, a)))}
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


def resume_imports() -> None:
    _prune_imports()
    for state in IMPORT_DIR.glob("*.json"):
        job_id, job = state.stem, _job_load(state.stem) or {}
        upload = IMPORT_DIR / f"{job_id}.docx"
        if job.get("status") == "running":
            if upload.exists():
                log.info("resuming import %s (%s)", job_id, job.get("filename"))
                _start_import(job_id, upload.read_bytes(), job.get("filename"))
            else:
                _job_save(job_id, {**job, "status": "error", "code": 410, "detail": "Mất file tạm khi server khởi động lại – import lại file"})


@app.post("/api/certs/{cert_id}/import")
async def import_request(cert_id: str, file: UploadFile = File(...), background: bool = False):
    """background=1: answer at once with a job id (long files take minutes; proxies cut requests at ~100 s)."""
    get_cert(cert_id)
    name = (file.filename or "").lower()
    if not name.endswith((".docx", ".doc")):
        raise HTTPException(415, "Chỉ hỗ trợ file Word .docx hoặc .doc")
    data = await _read_limited(file)
    if not background:
        return await _import_file(data, file.filename)
    job_id = uuid.uuid4().hex[:12]
    _prune_imports()
    (IMPORT_DIR / f"{job_id}.docx").write_bytes(data)
    _job_save(job_id, {"status": "running", "at": time.time(), "cert": cert_id, "filename": file.filename})
    _start_import(job_id, data, file.filename)
    return {"job": job_id}


@app.get("/api/import-jobs/{job_id}")
async def import_job(job_id: str):
    job = _job_load(job_id) if re.fullmatch(r"[0-9a-f]{12}", job_id) else None
    if not job:
        raise HTTPException(404, "Không tìm thấy lượt import – import lại file")
    out = {"status": job["status"], "elapsed": round(time.time() - job["at"])}
    if job["status"] == "running":
        fraction, attempt = import_progress.get(job_id, (0.0, 1))
        out.update(progress=round(fraction, 2), attempt=attempt)
    elif job["status"] == "done":
        out["result"] = job["result"]
    else:
        out.update(code=job["code"], detail=job["detail"])
    return out


async def _import_file(data: bytes, filename: Optional[str], progress=None) -> dict:
    if not data.startswith(b"PK"):
        try:
            data = await asyncio.to_thread(request_import.doc_to_docx, data)
        except Exception:
            log.exception("doc conversion failed for %s", filename)
            raise HTTPException(422, "Không đọc được file .doc này – thử mở bằng Word và lưu lại thành .docx")
    try:
        result = await request_import.extract(data, progress=progress)
    except httpx.HTTPError:
        log.exception("import: AI unreachable")
        raise HTTPException(503, "AI đang khởi động, thử lại sau ít phút")
    except Exception as exc:
        log.exception("import failed")
        raise HTTPException(422, f"Không trích xuất được nội dung file này ({exc})" if isinstance(exc, ValueError) else "Không trích xuất được nội dung file này")
    groups = []
    warnings = result.setdefault("canh_bao", [])
    for group in result.get("danh_muc", []):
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
    return {
        "filename": filename,
        "info": {"so": result.get("so_chung_thu", ""), "don_vi": result.get("don_vi_yeu_cau", ""), "ngay": result.get("ngay", "")},
        "groups": groups,
        "warnings": warnings,
    }


# ---------- routes: images ----------

@app.get("/api/certs/{cert_id}/images")
async def list_images(cert_id: str, since: Optional[float] = None):
    """Without `since`: the full list (unchanged legacy shape). With `since` (the `now` of the previous reply, 0 at first):
    only rows changed since then plus ids deleted since then, with ai.text left out (GET /api/images/{id} has it)."""
    if since is None:
        return [db.image_to_dict(r) for r in db.query("SELECT * FROM images WHERE cert_id=? ORDER BY created_at", (cert_id,))]
    now = db.db_now()
    full = since <= 0 or since < now - TOMBSTONE_DAYS * 86400 + 3600
    rows = db.query("SELECT * FROM images WHERE cert_id=? AND updated_at >= ? ORDER BY created_at", (cert_id, 0 if full else since))
    deleted = [] if full else [r["id"] for r in db.query("SELECT id FROM deleted_images WHERE cert_id=? AND deleted_at >= ?", (cert_id, since))]
    return {"images": [db.image_to_dict(r, lite=True) for r in rows], "deleted": deleted, "full": full, "now": now,
            "seq": _sequence(cert_id) if full or rows or deleted else None}


def _units(group: dict) -> int:
    try:
        return max(0, int(group.get("units") or 0))
    except (TypeError, ValueError):
        return 0


def _sequence(cert_id: str) -> dict:
    """Shooting-order placement per group (app.sequence) and the fused serials of its repeated shots (app.fuse), recomputed
    from all of the cert's photos on every change."""
    cert = db.query_one("SELECT data FROM certificates WHERE id=?", (cert_id,))
    if not cert:
        return {}
    imgs = [db.image_to_dict(r) for r in db.query("SELECT * FROM images WHERE cert_id=? AND purged=0", (cert_id,))]
    out = {}
    learned = fuse.patterns()
    for group in json.loads(cert["data"]).get("groups") or []:
        mine = [i for i in imgs if i["group_id"] == group.get("id")]
        if mine and group.get("item"):
            out[group["id"]] = sequence.resolve(mine, group["item"])
            fused = fuse.resolve(mine, group["item"], out[group["id"]]["kinds"], learned, _units(group))
            if fused:
                out[group["id"]]["fuse"] = fused
    return out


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
):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", group_id) or not -1 <= unit < 1000:
        raise HTTPException(400, "Tham số không hợp lệ")
    cert = get_cert(cert_id)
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
            (image_id, cert_id, group_id, unit, sha256, content_sha, filename or file.filename, f"{prefix}.jpg", f"{prefix}_thumb.jpg",
             original_key, original_size or len(data), taken_at, taken_src, db.now()),
        )
    except sqlite3.IntegrityError:
        for key in (f"{prefix}.jpg", f"{prefix}_thumb.jpg", original_key):
            if key:
                storage.delete(key)
        existing = db.query_one("SELECT * FROM images WHERE cert_id=? AND sha256=?", (cert_id, sha256))
        if not existing:
            raise HTTPException(404, "Không tìm thấy chứng thư")
        return {**db.image_to_dict(existing), "duplicate": True}
    queue.put_nowait(image_id)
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
        queue.put_nowait(image_id)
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


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
