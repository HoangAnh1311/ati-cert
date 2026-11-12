"""Certificate draft built from configuration files: the three-column editor of step 1 (static/app.js, cfg*).

Certificate data keys (next to info / groups / chips of the photo flow, which stay untouched):
  cfg_sources: [{name, sha, size, at, machines: [{stt, title, file}], lines: [text]}]  text-only snapshot of each uploaded file
  cfg_stts:    the STTs the user picked for this certificate
  cfg_draft:   the CertDraft (app.certdraft) as parsed, then as edited by the user

The uploaded .docx are kept like draft certificates (draft_export.DRAFT_DIR/<cert_id>/cfg/<sha>.docx, removed with the
certificate and after the retention period) with their pictures blanked: the server stores no photos. Stored files
are read again when picking STTs or retrying a previously empty machine list.
"""
import asyncio
import copy
import hashlib
import io
import json
import logging
import re
import time
import zipfile
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import Response

from . import cert_import, config, db, draft_export, request_import

from . import cert_writer, config_import, fill, sequence

log = logging.getLogger("gskt.cfg")
router = APIRouter()
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MAX_FILES = 20


def _load(cert_id: str) -> dict:
    row = db.query_one("SELECT data FROM certificates WHERE id=?", (cert_id,))
    if not row:
        raise HTTPException(404, "Không tìm thấy chứng thư")
    return json.loads(row["data"])


def _store(cert_id: str, data: dict) -> None:
    db.execute("UPDATE certificates SET data=?, updated_at=? WHERE id=?", (json.dumps(data, ensure_ascii=False), db.now(), cert_id))


def _folder(cert_id: str):
    if not re.fullmatch(r"[0-9a-f]{12}", cert_id):
        raise HTTPException(400, "Mã chứng thư không hợp lệ")
    return draft_export.DRAFT_DIR / cert_id / "cfg"


def _blank_media(data: bytes) -> bytes:
    """The same .docx with every embedded picture emptied (text, tables and numbering untouched)."""
    src = zipfile.ZipFile(io.BytesIO(data))
    if not any(i.filename.startswith("word/media/") for i in src.infolist()):
        return data
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            dst.writestr(info, b"" if info.filename.startswith("word/media/") else src.read(info.filename))
    return out.getvalue()


def _files(cert_id: str, data: dict) -> list:
    """[(name, bytes)] of the certificate's stored configuration files, in upload order."""
    folder = _folder(cert_id)
    out = []
    for s in data.get("cfg_sources") or []:
        path = folder / f"{s['sha']}.docx"
        if path.exists():
            out.append((s["name"], path.read_bytes()))
    return out


def _retry_empty_sources(cert_id: str, data: dict) -> None:
    """Recover previously unrecognized uploads in memory; never rebuild the edited draft on open."""
    for source in data.get("cfg_sources") or []:
        if source.get("machines") or not re.fullmatch(r"[0-9a-f]{12}", source.get("sha") or ""):
            continue
        path = _folder(cert_id) / f"{source['sha']}.docx"
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        source["machines"] = config_import.machines_in([(source["name"], raw)])


def _engine() -> dict:
    return {"parser": "real", "writer": "real"}


