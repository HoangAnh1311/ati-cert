"""Export of a certificate that came from a draft certificate: the uploaded draft .docx is the document, patched in place.

The person who wrote the draft already did "request -> certificate" by hand, so the draft is kept as written:
  preserved: every word of it – names, notes such as "(integrated into the main unit)", headings ("Supplied with:"), row
             order, the general sections (packaging, condition, conclusion…), formatting, header / footer, page fields, and
             every part of the .docx other than word/document.xml (copied byte for byte). Nothing to patch -> the
             export is the uploaded file itself.
  patched:   only values the app is responsible for, inside the run that holds them (its formatting kept):
             - SN: filled from the photos where the draft left it blank (inline "SN:" or the cells of the APPENDIX
               SERIAL NUMBER tables); a new "SN: …" line only for a labelled row whose draft has no SN line at all;
             - Model / REF / Year of manufacture / Manufacturer / Country of manufacture: where the draft left them blank or a placeholder
               ("…", "---"), or the user changed them in the app (row edit or override).
             A draft value that differs from the photo reading is a conflict: the draft text wins unless the user
             picks the photo value (cert data "draft_picks": [conflict id]).
Supplemental requests are appended to the results table. Other unmatched edits are listed as notes.

Base documents live in DATA_DIR/drafts/<cert_id>/<doc_id>.docx (the doc id of cert_import.save_doc), are removed with
the certificate and, like images, RETENTION_DAYS after an exported certificate was exported.
"""
import copy
import re
import shutil
import time
import zipfile
from io import BytesIO
from pathlib import Path
from typing import Optional

from docx.oxml.ns import qn
from lxml import etree

from . import cert_import as ci
from . import config, docgen

DRAFT_DIR = config.DATA_DIR / "drafts"
SPACE = "{http://www.w3.org/XML/1998/namespace}space"
FIELDS = [("model", "Model"), ("ky_ma_hieu", "Ký mã hiệu"), ("ref", "REF"), ("year", "Năm sản xuất"), ("maker", "Hãng sản xuất"),
          ("country", "Nước sản xuất")]
ITEM_KEYS = {"main": {"model": "model", "ky_ma_hieu": "ky_ma_hieu", "ref": "ref", "year": "nam_sx", "maker": "hang_sx", "country": "nuoc_sx"},
             "acc": {"model": "model", "ky_ma_hieu": "ky_ma_hieu", "ref": "ref", "year": "nam", "maker": "hang", "country": "nuoc"}}


# ---------- base documents ----------

def _safe(name: str) -> bool:
    return bool(re.fullmatch(r"[0-9a-f]{12}", name or ""))


def save_base(cert_id: str, doc_id: str, data: bytes) -> None:
    if not (_safe(cert_id) and _safe(doc_id)):
        return
    folder = DRAFT_DIR / cert_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{doc_id}.docx").write_bytes(data)


def base_of(cert_id: str, data: dict) -> Optional[tuple[str, Path]]:
    """(doc id, path) of the draft the certificate's draft rows come from (the most rows; the newest file on a tie)."""
    counts: dict = {}
    for g in data.get("groups") or []:
        src = g.get("source") or {}
        if src.get("kind") == "draft" and _safe(src.get("doc")):
            counts[src["doc"]] = counts.get(src["doc"], 0) + 1
    found = [(n, (DRAFT_DIR / cert_id / f"{d}.docx"), d) for d, n in counts.items() if _safe(cert_id) and (DRAFT_DIR / cert_id / f"{d}.docx").exists()]
    if not found:
        return None
    n, path, doc_id = max(found, key=lambda x: (x[0], x[1].stat().st_mtime))
    return doc_id, path


def delete_bases(cert_id: str) -> None:
    if _safe(cert_id):
        shutil.rmtree(DRAFT_DIR / cert_id, ignore_errors=True)


def purge_bases(expired: set, known: set) -> int:
    """Remove the drafts of certificates exported before the retention cutoff (`expired`) and of deleted ones."""
    removed = 0
    if not DRAFT_DIR.exists():
        return 0
    for folder in DRAFT_DIR.iterdir():
        if folder.is_dir() and (folder.name in expired or folder.name not in known):
            shutil.rmtree(folder, ignore_errors=True)
            removed += 1
    return removed


# ---------- the document part ----------

def _main_part(z: zipfile.ZipFile) -> str:
    try:
        rels = etree.fromstring(z.read("_rels/.rels"))
        for rel in rels:
            if rel.get("Type", "").endswith("/officeDocument"):
                return rel.get("Target").lstrip("/")
    except (KeyError, etree.XMLSyntaxError):
        pass
    return "word/document.xml"


def _load(data: bytes):
    z = zipfile.ZipFile(BytesIO(data))
    name = _main_part(z)
    root = etree.fromstring(z.read(name))
    return z, name, root


def _save(data: bytes, z: zipfile.ZipFile, name: str, root) -> bytes:
    xml = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    out = BytesIO()
    with zipfile.ZipFile(out, "w") as zout:
        for info in z.infolist():
            zout.writestr(info, xml if info.filename == name else z.read(info.filename))
    return out.getvalue()


