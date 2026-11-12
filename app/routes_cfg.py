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


def _row_nodes(machine: dict) -> dict:
    """Step-2 row keys of a configuration machine (as static/app.js cfgGroup builds them): "main" is the machine with its
    main-body row, "a1".. the other rows in reading order."""
    flat = []

    def walk(nodes):
        for n in nodes or []:
            flat.append(n)
            walk(n.get("children"))
    walk(machine.get("children"))
    if flat and (flat[0].get("main") or re.fullmatch(r"(?i)\s*máy chính\s*", flat[0].get("text") or "")):
        flat = flat[1:]
    return {"main": machine, **{f"a{i}": n for i, n in enumerate(flat, start=1)}}


def _with_labels(cert_id: str, data: dict, draft: dict) -> dict:
    """The draft with each row's label values (app.fill) from the photos placed on it: the reviewer's placement (chips)
    first, else the shooting-order placement (app.sequence)."""
    out = copy.deepcopy(draft)
    machines = {m.get("id"): m for m in out.get("machines") or []}
    groups = [g for g in data.get("groups") or [] if (g.get("source") or {}).get("kind") == "cfg" and g.get("item")]
    if not groups:
        return out
    imgs = [db.image_to_dict(r) for r in db.query("SELECT * FROM images WHERE cert_id=? AND purged=0", (cert_id,))]
    chips = data.get("chips") or {}
    for g in groups:
        machine = machines.get(g["source"].get("cfg"))
        mine = [i for i in imgs if i.get("group_id") == g["id"] and i.get("ai")]
        if machine is None or not mine:
            continue
        kinds = sequence.resolve(mine, g["item"])["kinds"]
        row_of = {iid: k.get("kind") for iid, k in kinds.items() if k.get("kind") not in (None, "", "other")}
        for key, cols in (g.get("cells") or {}).items():
            for col in cols or []:
                for cid in col or []:
                    for iid in (chips.get(cid) or {}).get("images") or []:
                        row_of[iid] = key
        others = [m for m in out["machines"] if m is not machine]
        for key, node in _row_nodes(machine).items():
            photos = [i for i in mine if row_of.get(i["id"]) == key]
            if photos:
                try:
                    node["label"] = fill.row_fields(photos, node, machine, others)
                except Exception:
                    log.exception("label fill failed for %s %s", g["id"], key)
    return out


def _preview(draft: Optional[dict]) -> Optional[str]:
    if not draft:
        return None
    try:
        return cert_writer.preview_html(draft)
    except Exception:
        log.exception("certificate preview failed")
        return None


def _state(data: dict) -> dict:
    sources = data.get("cfg_sources") or []
    return {"files": [{k: s.get(k) for k in ("name", "sha", "size", "at", "machines", "lines")} for s in sources],
            "machines": sorted((m for s in sources for m in s.get("machines") or []), key=_stt_key),
            "stts": data.get("cfg_stts") or [], "draft": data.get("cfg_draft"), "engine": _engine()}


def _stt_key(m: dict):
    stt = str(m.get("stt", ""))
    return (0, int(stt), "") if stt.isdigit() else (1, 0, stt)


async def _read(upload: UploadFile) -> bytes:
    data = await upload.read(config.MAX_UPLOAD_MB * 1024 * 1024 + 1)
    if len(data) > config.MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(413, f"File vượt quá {config.MAX_UPLOAD_MB} MB")
    if not data.startswith(b"PK"):
        try:
            data = await asyncio.to_thread(request_import.doc_to_docx, data)
        except Exception:
            raise HTTPException(422, f"Không đọc được {upload.filename} – thử mở bằng Word và lưu lại thành .docx")
    return data


