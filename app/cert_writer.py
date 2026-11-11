"""Certificate writer: CertDraft -> the Word certificate template (and the same result table as HTML); a finished certificate -> CertDraft.

Result table, the inspector's layout: STT | [contract item number] | Item name and type | Quantity.
  machine row: STT (and contract item number), bold title, the header lines verbatim, italic closing line (Machine.intro), qty;
  child rows:  the main-body row first (the source's own line, or a plain "Main unit" for a machine without children), then
               the supplied rows. The STT (and contract item number) cells of all child rows of a machine are
               ONE vertically merged cell (only those columns). Level-1 rows have no bullet, level 2+ start with "- "
               (level 3+ indented by INDENT per level); a row with children ends with an italic intro wording.
  With a contract item number column the STT column numbers the machines 1, 2, … and contract item number holds Machine.stt_hd (or stt).
  Quantities are Qty.raw verbatim; a row without one stays empty and is highlighted (warnings() lists it).
Label values (LabelFields) become lines of their row: Model, REF, LOT, SN (all distinct values joined "; "; several REFs
each with its own LOT/SN print as REF/LOT/SN groups), then "Year of manufacture" (only when the label has a year) after the
manufacturing lines (Manufacturer / Country of manufacture / Origin), else after SN. A Model line already in the row takes the label's
model; a REF on a label without model replaces the row's Model/Product code line. A flagged value is printed highlighted
(docx) / with class "flagged" (HTML).

read_final is the inverse on a finished certificate: label lines (REF/LOT/SN/Year of manufacture, tolerant to stray letters such
as "cSN:", "thREF:") move to `label`; Model lines stay in `lines` and their value is copied to `label.model`.
"""
import copy
import html
import os
import re
import unicodedata
from io import BytesIO
from pathlib import Path
from typing import List, Optional

from docx import Document
from docx.oxml.ns import qn
from lxml import etree

from . import cert_import, config, docgen, draft_export
from .certdraft import CertDraft, LabelFields, Machine, Node, Qty

TEMPLATE_PATH = Path(os.getenv("GSKT_CERT_TEMPLATE", str(config.BASE_DIR / "templates" / "configuration.docx")))
DEFAULT_INTRO = "Cung cấp bao gồm:"
MAIN_ROW = "Máy chính"
BULLET = "- "
INDENT = 284  # twips per level below 2 (0.5 cm)
SPACE = "{http://www.w3.org/XML/1998/namespace}space"
HIGHLIGHT = "FFFF00"

# ---------- text helpers ----------


def fold(text: str) -> str:
    text = unicodedata.normalize("NFD", text or "").replace("đ", "d").replace("Đ", "D")
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", text).strip().lower()


def _nfc(text) -> str:
    return unicodedata.normalize("NFC", text or "")


_INTRO = re.compile(r"(?i)(?:[,;]\s*)?(?:cung cấp\s+)?(?:(?:tối thiểu|bao gồm|kèm theo|gồm có|gồm)\s*)+:\s*$")
_NOTE = re.compile(r"^\s*[(\[].*[)\]]\s*$")
_KV = re.compile(r"^\s*([^:：]{1,60}?)\s*[:：]\s*(.*?)\s*$")
_YEAR = re.compile(r"^\d{4}(\s*[;,]\s*\d{4})*$")


def intro_tail(text: str) -> int:
    """Start of the intro wording ("Included equipment:", ", includes at least:") at the end of `text`, or -1."""
    m = _INTRO.search(_nfc(text))
    return m.start() if m else -1


def _split_kv(line: str):
    m = _KV.match(line or "")
    return (m.group(1), m.group(2)) if m else (None, None)


def label_field(key: str, value: str = "") -> Optional[str]:
    """"model" / "ref" / "lot" / "sn" / "year" for the key of a label line, else None. Up to 3 stray lowercase letters
    glued before an upper-case code key are typing slips ("cSN", "thREF")."""
    raw = (key or "").strip()
    m = re.fullmatch(r"[a-zđ]{0,3}(SN|S/N|REF|LOT)", raw)
    if m:
        return {"SN": "sn", "S/N": "sn", "REF": "ref", "LOT": "lot"}[m.group(1)]
    f = fold(raw)
    if re.fullmatch(r"(so )?(s ?/ ?n|sn|serial( number| no\.?)?|seri(al)?)( may chinh)?", f):
        return "sn"
    if re.fullmatch(r"ref( no\.?)?", f):
        return "ref"
    if re.fullmatch(r"(so )?lot( no\.?)?", f):
        return "lot"
    if re.match(r"nam (san xuat|sx)\b", f) or (f == "nsx" and _YEAR.match((value or "").strip())):
        return "year"
    if re.match(r"(model|ky ma hieu|ma hieu)\b", f):
        return "model"
    return None


def info_kind(line: str) -> Optional[str]:
    """"owner" / "brand" / "maker" / "country" for a manufacturing-information line, else None."""
    key, value = _split_kv(line)
    if key is None:
        return None
    f = fold(key)
    if "chu so huu" in f:
        return "owner"
    if f.startswith("nhan hieu"):
        return "brand"
    if f == "hang" or re.match(r"(hang|nha|co so) (san xuat|sx)\b", f) or (f == "nsx" and not _YEAR.match(value)):
        return "maker"
    if f == "nuoc" or re.match(r"(nuoc (san xuat|sx)|xuat xu)\b", f):
        return "country"
    return None


def _values(text: str) -> List[str]:
    return [v.strip() for v in re.split(r"\s*[;,]\s*", text or "") if v.strip()]


# ---------- layout shared by the docx and the HTML ----------
# a line is a list of segments (text, style, flag): style "" | "b" | "i" | "label"; flag = the doubt shown for a flagged value

_FIELD_WORDS = {"model": r"model|ký mã hiệu|ky ma hieu", "ref": r"\bref\b", "lot": r"\blot\b",
                "sn": r"\bs/?n\b|serial|seri", "year": r"năm|nam sx|year|\bnsx\b"}


def _flagger(label: LabelFields):
    """flag(field, value) -> the doubt text when that value is flagged. A flag naming no field nor value of the row marks
    every label value of the row (a doubt is never silently printed)."""
    flags = [f for f in (label or {}).get("flags") or [] if f and f.strip()]

    def hits(field, value):
        return [f for f in flags if (value and value.lower() in f.lower()) or re.search(_FIELD_WORDS[field], f, re.I)]

    values = [("model", label.get("model")), ("ref", label.get("ref")), ("year", label.get("year"))]
    values += [("lot", v) for v in label.get("lot") or []] + [("sn", v) for v in label.get("sn") or []]
    values += [("ref", v) for v in _values(label.get("ref") or "")]
    anywhere = any(hits(f, v) for f, v in values if v)

    def flag(field, value):
        if not flags:
            return None
        found = hits(field, value) if anywhere else flags
        return "; ".join(found) or None
    return flag


def _value_line(key: str, values: List[str], field: str, flag) -> list:
    segs = [(f"{key}: ", "", None)]
    for i, v in enumerate(values):
        if i:
            segs.append(("; ", "", None))
        segs.append((v, "label", flag(field, v)))
    return segs


def label_lines(lines: List[str], label: LabelFields) -> List[list]:
    """The row's lines (after its first line) with the label values inserted, as segment lines."""
    label = label or {}
    flag = _flagger(label)
    out = [[(line, "", None)] for line in lines]
    model_at = next((i for i, line in enumerate(lines) if label_field(_split_kv(line)[0] or "") == "model"), None)
    model, refs = (label.get("model") or "").strip(), _values(label.get("ref") or "")
    lots, sns = [v for v in label.get("lot") or [] if v], list(dict.fromkeys(v.strip() for v in label.get("sn") or [] if v and v.strip()))
    block, at = [], None
    if model_at is not None and model:
        m = _KV.match(lines[model_at])
        out[model_at] = [(lines[model_at][:m.start(2)], "", None), (model, "label", flag("model", model))]
        at = model_at + 1
    elif model_at is not None and refs:
        out[model_at] = None
        at = model_at
    elif model_at is not None:
        at = model_at + 1
    elif model:
        block.append(_value_line("Model", [model], "model", flag))
    if len(refs) > 1 and (lots or sns) and len(lots) in (0, len(refs)) and len(sns) in (0, len(refs)):
        for i, ref in enumerate(refs):
            block.append(_value_line("REF", [ref], "ref", flag))
            if lots:
                block.append(_value_line("LOT", [lots[i]], "lot", flag))
            if sns:
                block.append(_value_line("SN", [sns[i]], "sn", flag))
    else:
        for key, field, values in (("REF", "ref", refs), ("LOT", "lot", lots), ("SN", "sn", sns)):
            if values:
                block.append(_value_line(key, values, field, flag))
    kinds = [info_kind(line) for line in lines]
    if at is None:
        at = next((i for i, k in enumerate(kinds) if k), None)
    if at is None:
        at = len(lines)
        while at > 0 and (_NOTE.match(lines[at - 1]) or intro_tail(lines[at - 1]) == 0):
            at -= 1
    year = (label.get("year") or "").strip()
    year_line = _value_line("Năm sản xuất", [year], "year", flag) if year else None
    last_info = max((i for i, k in enumerate(kinds) if k in ("maker", "country")), default=None)
    result = []
    for i, line in enumerate(out + [None]):
        if i == at:
            result.extend(block)
            if year_line and last_info is None:
                result.append(year_line)
        if line is not None:
            result.append(line)
        if year_line and i == last_info:
            result.append(year_line)
    return result


