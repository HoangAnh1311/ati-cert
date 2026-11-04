"""Draft certificates: detect them among uploaded Word files, read them deterministically (no AI) into
the certificate data the app uses, and compare an AI reading of the matching inspection request against them.

A draft is the company's own certificate layout (templates/certificate.docx and everything app.docgen writes):
title "INSPECTION CERTIFICATE", "No.: …", "Date: …", the general-info table (Requesting organization / Item name / Quantity /
Inspection scope), "INSPECTION RESULTS" and the result table "STT | [contract item number |] Item name and type | Quantity"
whose cells hold one "Label: value" per paragraph, optionally followed by a "APPENDIX SERIAL NUMBER" appendix.

Public API
    detect(data) -> {"kind": "draft" | "request", "signals": [...]}      (.docx bytes)
    parse(data)  -> {"info": {...}, "groups": [{"stt", "units", "item", "overrides"}], "warnings": [...], "appendix": [...]}
    compare(request, draft, request_text=None, strict=False) -> {"diffs": [...], "summary": {...}, "map": [...]}
    pair_score(request_text, draft) -> 0..1   (how well a request's raw text covers a draft's devices)

Pair records (for improving the request reader; text only, never images) live in <DATA_DIR>/pairs/ and are removed after
config.RETENTION_DAYS like other data:
    pairs/_docs/<doc_id>.json      one per imported file (a request or a draft), kept so a later upload can pair with it
        {"id", "kind": "request"|"draft", "filename", "at": unix time,
         "lines": [docx text lines as request_import.docx_lines renders them, "[Lnn] …" numbering not included],
         request only: "raw": raw LLM answer (last attempt) or "", "extract": request_import.extract() result,
                       "groups": AI groups as to_item() maps them, before catalog enrichment (accessory model/hang/nuoc kept)
         draft only:   "parsed": parse() result}
    pairs/<pair_id>/pair.json      one per request ↔ draft comparison
        {"id", "at", "cert": cert id, "request": {doc record above, or {"filename", "groups"} rebuilt from the cert},
         "draft": {doc record}, "diffs": compare()["diffs"], "summary": compare()["summary"], "map": compare()["map"]}

A diff: {"group": draft group index (0-based) or None, "row": "Group 01 · main unit" / "Group 01 · <accessory>",
         "acc": draft accessory key or None, "field": "model" | "ref" | … | "ghi_chu" | "sn_doc" | "row", "label": Vietnamese field name,
         "ai": request value, "draft": draft value,
         "type": "wrong" (both set, differ) | "missing" (AI left it empty) | "extra" (draft has none) |
                 "missing_row" | "extra_row" | "wrong_field" (the value is there, under another code label: REF read as
                 model) | "lookalike" (strict only: differs by O/0, I/1… only);
                 summary["errors"] counts wrong / missing / missing_row / extra_row / wrong_field that are not "absent"
                 and not "outside" (a device the request lists but this draft does not certify)
                 ("extra" = the AI kept a value the draft does not print: listed, not counted as a misread),
         "absent": True when the draft value does not occur anywhere in the request text (the request never said it,
                   so it is not a reading mistake; only set when request_text is given)}
"""
import json
import re
import time
import unicodedata
import uuid
from io import BytesIO
from pathlib import Path
from typing import Optional

import httpx
from docx import Document
from docx.oxml.ns import qn

from . import config, docgen, vision
from .verify import LOOKALIKE

PAIR_DIR = config.DATA_DIR / "pairs"
DOC_DIR = PAIR_DIR / "_docs"


def nfc(text) -> str:
    return unicodedata.normalize("NFC", str(text or ""))


# ---------- reading the .docx ----------

class Line(str):
    """A text line of the document that remembers where it is: paragraph element `p`, manual-line-break segment `seg`."""
    p = None
    seg = 0


class Cell(list):
    """[(Line, bold)] of one table cell plus the cell element `tc` (None for a merged continuation)."""
    tc = None


def _line(text: str, p, seg: int) -> Line:
    line = Line(text)
    line.p, line.seg = p, seg
    return line


def _para_lines(p) -> list[str]:
    """One paragraph as its manual-line-break separated parts (tabs -> spaces)."""
    out = [""]
    for r in p.iter(qn("w:r")):
        for child in r:
            if child.tag == qn("w:t"):
                out[-1] += child.text or ""
            elif child.tag in (qn("w:tab"), qn("w:ptab")):
                out[-1] += " "
            elif child.tag == qn("w:cr") or (child.tag == qn("w:br") and child.get(qn("w:type")) in (None, "textWrapping")):
                out.append("")
            elif child.tag == qn("w:noBreakHyphen"):
                out[-1] += "-"
    return [_line(nfc(re.sub(r"\s{2,}", " ", part).strip()), p, k) for k, part in enumerate(out) if part.strip()]


def _bold(p) -> bool:
    for r in p.iter(qn("w:r")):
        if not "".join(t.text or "" for t in r.iter(qn("w:t"))).strip():
            continue
        rpr = r.find(qn("w:rPr"))
        b = rpr.find(qn("w:b")) if rpr is not None else None
        return b is not None and b.get(qn("w:val")) not in ("0", "false")
    return False


def _cell_lines(tc) -> list[tuple[str, bool]]:
    out = []
    for p in tc.iter(qn("w:p")):
        bold = _bold(p)
        out += [(line, bold) for line in _para_lines(p)]
    return out


def _cells(tr) -> list:
    out = []
    for tc in tr.findall(qn("w:tc")):
        tcpr = tc.find(qn("w:tcPr"))
        vm = tcpr.find(qn("w:vMerge")) if tcpr is not None else None
        cont = vm is not None and vm.get(qn("w:val")) in (None, "continue")
        cell = Cell([] if cont else _cell_lines(tc))
        cell.tc = None if cont else tc
        out.append(cell)
    return out


def _text(lines) -> str:
    return " / ".join(t for t, _ in lines)


def _body(data):
    """The w:body element of .docx bytes, or `data` itself when it already is one (in-place export works on the XML)."""
    return Document(BytesIO(data)).element.body if isinstance(data, (bytes, bytearray)) else data


def _blocks(data) -> list:
    """Body in order: ("p", [lines], bold) and ("t", [[cell lines] per row])."""
    out = []
    for block in _body(data).iterchildren():
        if block.tag == qn("w:p"):
            lines = _para_lines(block)
            if lines:
                out.append(("p", lines, _bold(block)))
        elif block.tag == qn("w:tbl"):
            out.append(("t", [_cells(tr) for tr in block.iter(qn("w:tr")) if tr.getparent() is block or tr.getparent().getparent() is block]))
    return out


# ---------- detection ----------

TITLE = re.compile(r"(?i)^\W*chứng\s+thư\s+giám\s+định\W*$")
NUMBER = re.compile(r"(?i)^\s*số\s*[:：]\s*\S")
RESULT = re.compile(r"(?i)^\W*(?:[IVX]+|\d+)?[.)]?\s*kết\s+quả\s+giám\s+định\b")
GENERAL = re.compile(r"(?i)^\W*(?:[IVX]+|\d+)?[.)]?\s*thông\s+tin\s+chung\b")
NAME_HEAD = re.compile(r"(?i)tên\s+hàng")
QTY_HEAD = re.compile(r"(?i)^\W*số\s+lượng\W*$")
APPENDIX = re.compile(r"(?i)^\W*phụ\s+lục\s+serial")


def _result_table(rows) -> Optional[dict]:
    """Column layout of a certificate result table: a header with "Item name…" and "Quantity" as the last column."""
    for i, row in enumerate(rows[:2]):
        heads = [_text(c) for c in row]
        if len(heads) >= 2 and QTY_HEAD.match(heads[-1]) and any(NAME_HEAD.search(h) for h in heads[:-1]):
            name = next(k for k, h in enumerate(heads) if NAME_HEAD.search(h))
            stt = next((k for k, h in enumerate(heads[:name]) if re.fullmatch(r"(?i)\W*(stt|tt|số\s*tt)\W*", h)), None)
            ref = next((k for k, h in enumerate(heads[:name]) if k != stt and re.search(r"(?i)stt|hđ|hợp\s*đồng|theo", h)), None)
            return {"header": i, "n": len(heads), "name": name, "stt": stt, "ref_stt": ref}
    return None


def detect(data: bytes) -> dict:
    """"draft" when the file is laid out as an inspection certificate: the title on its own line near the top, the result
    table, and at least three of its other fixed parts (certificate number, INSPECTION RESULTS, GENERAL INFORMATION, the "Requesting organization" row), one of them a general-info part. A request that merely mentions
    "inspection certificate" in a sentence or a heading like "Request for an inspection certificate" is not one."""
    try:
        blocks = _blocks(data)
    except Exception:
        return {"kind": "request", "signals": []}
    signals = []
    paras = [(i, line) for i, b in enumerate(blocks) if b[0] == "p" for line in b[1]]
    head = [line for i, line in paras if i < 8][:8]
    if any(TITLE.match(line) for line in head):
        signals.append("title")
    if any(NUMBER.match(line) for line in head):
        signals.append("so")
    if any(RESULT.match(line) for _, line in paras):
        signals.append("ket_qua")
    if any(GENERAL.match(line) for _, line in paras):
        signals.append("thong_tin_chung")
    for b in blocks:
        if b[0] != "t":
            continue
        if _result_table(b[1]):
            signals.append("bang_ket_qua")
        if any(re.match(r"(?i)\W*đơn\s+vị\s+yêu\s+cầu\s+giám\s+định", _text(c)) for row in b[1] for c in row[:3]):
            signals.append("don_vi_yeu_cau")
    signals = list(dict.fromkeys(signals))
    parts = set(signals) & {"so", "ket_qua", "thong_tin_chung", "don_vi_yeu_cau"}
    draft = "title" in signals and "bang_ket_qua" in signals and len(parts) >= 3 and parts & {"thong_tin_chung", "don_vi_yeu_cau"}
    return {"kind": "draft" if draft else "request", "signals": signals}


