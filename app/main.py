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


app = FastAPI(title="GSKT – Chứng thư giám định")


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


# ---------- routes: catalog ----------
