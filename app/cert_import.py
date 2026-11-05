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


# ---------- labels ----------

LABEL_LINE = re.compile(r"^\s*([^:：]{1,80}?)\s*[:：]\s*(.*)$")
QUALIFIER = re.compile(r"(?i)\(?\s*máy\s+ch[íi]nh\s*\)?")
FIELD_RULES = [
    ("chu_so_huu", r"(?:hãng\s*,?\s*(?:nước\s*)?)?chủ\s*s[ởỡ]\s*hữu|hãng,?\s*nước\s*chủ\s*s[ởỡ]\s*hữu"),
    ("maker", r"hãng(?:\s*sản\s*xuất|\s*sx)?(?:\s*/\s*cơ\s*sở\s*sản\s*xuất)?|nhà\s*sản\s*xuất|cơ\s*sở\s*sản\s*xuất|manufacturer"),
    ("country", r"nước\s*sản\s*xuất|nước\s*sx|xuất\s*xứ|nước|origin"),
    ("year", r"năm\s*(?:sản\s*xuất|sx)"),
    ("sn", r"(?:số\s*)?(?:s\s*/\s*n|sn|serial(?:\s*number)?|seri(?:al)?|số\s*seri(?:al)?)"),
    ("lot", r"(?:số\s*)?lot(?:\s*no\.?)?|số\s*lô"),
    ("ref", r"(?:mã\s*)?ref(?:\s*no\.?)?|cat\.?\s*no\.?|mã\s*hàng|part\s*no\.?"),
    ("product_code", r"mã\s*sản\s*phẩm"),
    ("model", r"model(?:\s*/\s*ký\s*mã\s*hiệu)?|chủng\s*loại|kiểu"),
    ("ky_ma_hieu", r"ký\s*mã\s*hiệu|mã\s*hiệu|ký\s*hiệu"),
    ("nhan_hieu", r"nhãn\s*hiệu|thương\s*hiệu|tên\s*thương\s*mại"),
]
FIELD_RULES = [(f, re.compile(rf"(?i)^(?:{p})$")) for f, p in FIELD_RULES]
APPENDIX_NOTE = re.compile(r"(?i)\bph[ụu]c?\s*l[ụu]c\b")
HEADER_LINE = re.compile(r"(?i)^(?:(?:[\w\s,]{0,30}\s)?bao\s+gồm\s*:?|(?:[\w\s,]{0,30}\s)?(?:kèm\s+theo|gồm)\s*:|\W*cấu\s+hình[\w\s,]{0,40}:)\s*$")
# a part of the main unit: built in / integrated, or the "Main unit" line itself; it carries no label of its own
INTEGRATED = re.compile(r"(?i)\btích\s*hợp\b|\b(?:gắn|lắp)\s+(?:liền|sẵn|cố\s+định)\b|(?<!kèm\s)\b(?:trên|theo|liền|vào)\s+(?:chính\s+máy|máy\s+chính|thân\s+máy)\b|\bbuilt[\s-]*in\b|\bintegrated\b")
MAIN_BODY = re.compile(r"(?i)^\W*(?:máy\s+chính|thân\s+máy|thiết\s+bị\s+chính|bộ\s+máy\s+chính|thân\s+chính|main\s+(?:unit|body))\W*$")


def label_field(label: str) -> Optional[str]:
    key = re.sub(r"\s+", " ", QUALIFIER.sub(" ", nfc(label).lower())).strip(" :.-")
    for field, rule in FIELD_RULES:
        if rule.match(key):
            return field
    return None


def _split_line(line: str):
    m = LABEL_LINE.match(line)
    if not m:
        return None
    field = label_field(m.group(1))
    if not field:
        return None
    return field, m.group(1).strip(), m.group(2).strip().lstrip(":：").strip()


def _sns(value: str) -> list[str]:
    return [s for s in (t.strip(" .") for t in re.split(r"[;,\n]|\s+/\s+", value or "")) if s]


def _qty(text: str) -> tuple[float, str]:
    m = re.match(r"^\s*0*(\d+(?:[.,]\d+)?)\s*(.*?)\s*\.?\s*$", nfc(text))
    if not m:
        return 0.0, nfc(text).strip()
    return float(m.group(1).replace(",", ".")), m.group(2).strip()


def _num(x: float):
    x = round(float(x), 9)
    return int(x) if x.is_integer() else x


# docgen's default line labels, in print order; a row printed with exactly these (in this order) needs no custom "muc"
MAIN_DEFAULT = [(e["f"], e["label"]) for e in docgen._with_codes(docgen.MAIN_MUC)]
ACC_DEFAULT = [(e["f"], e["label"]) for e in docgen._with_codes(docgen.ACC_MUC)]


def _is_default(seen: list, default: list) -> bool:
    pos = 0
    for field, label in seen:
        while pos < len(default) and default[pos][0] != field:
            pos += 1
        if pos == len(default) or nfc(default[pos][1]).lower() != nfc(label).lower():
            return False
        pos += 1
    return True


def _read_fields(lines: list[str], main: bool) -> dict:
    """Label lines of one result cell (after the name / description lines) -> fields, the label order (for "muc"),
    unlabelled extra lines and the trailing "Included equipment:" header."""
    out = {"fields": {}, "order": [], "extra": [], "header": "", "pairs": [], "at": {}, "multi": set()}
    lines = list(lines)
    if lines and HEADER_LINE.match(lines[-1]):
        out["header"] = lines.pop()
    for line in lines:
        hit = _split_line(line)
        if not hit:
            out["order"].append(("", line))
            out["extra"].append(line)
            continue
        field, label, value = hit
        if field in out["fields"] and field in ("lot", "sn"):
            out["fields"][field] += "; " + value
            out["multi"].add(field)
            continue
        out["at"].setdefault(field, line)
        if field in out["fields"]:
            out["order"].append(("", line))
            out["extra"].append(line)
            continue
        out["fields"][field] = value
        out["order"].append((field, label))
    f = out["fields"]
    if "product_code" in f:
        # "Product code" is docgen's label for the model; next to a separate model / type line it is the product code (REF)
        target = "model" if not ("model" in f or "ky_ma_hieu" in f) else "ref" if "ref" not in f else None
        value = f.pop("product_code")
        out["order"] = [(target or "", lab if target else f"{lab}: {value}") if fld == "product_code" else (fld, lab) for fld, lab in out["order"]]
        line = out["at"].pop("product_code", None)
        if target:
            f[target] = value
            out["at"][target] = line
        else:
            out["extra"].append(value)
    return out


def _title_split(text: str) -> tuple[str, str]:
    """"Power supply (Supplied with the main unit)" -> ("Power supply", "Supplied with the main unit")."""
    m = re.match(r"^(.*\S)\s*\(\s*([^()]*?)\s*\)\s*$", text)
    if m and m.group(1).strip(" -+–"):
        return m.group(1), m.group(2)
    return text, ""


def _spec(order: list, fields: dict, default: list, printed: set) -> Optional[list]:
    """Custom "muc" when the draft's labels / order differ from docgen's defaults; lines docgen would not print from a field
    (product code next to a model, a second LOT…) become fixed text lines."""
    muc = []
    for field, label in order:
        if not field:
            muc.append({"value": label})
        elif field in printed:
            muc.append({"f": field, "label": label})
        else:
            muc.append({"value": f"{label}: {fields[field]}"})
    seen = [(f, lab) for f, lab in order if f]
    if all(e.get("f") for e in muc) and _is_default(seen, default):
        return None
    return muc


def _main_item(cell: list[tuple[str, bool]], qty: tuple[float, str]) -> tuple[dict, dict, list]:
    texts = [t for t, _ in cell]
    name = texts[0] if texts else ""
    rest = texts[1:]
    mo_ta = ""
    if rest and re.fullmatch(r"\(.*\)", rest[0]):
        mo_ta = rest.pop(0)[1:-1].strip()
    r = _read_fields(rest, True)
    f = r["fields"]
    sn_value = f.get("sn", "")
    appendix = bool(APPENDIX_NOTE.search(sn_value))
    item = {
        "key": f.get("model") or name,
        "ten_hang": name,
        "mo_ta": mo_ta,
        "model": f.get("model", ""),
        "ky_ma_hieu": f.get("ky_ma_hieu", ""),
        "ref": f.get("ref", ""),
        "lot": f.get("lot", ""),
        "sn_doc": [] if appendix else _sns(sn_value),
        "nam_sx": f.get("year", ""),
        "nhan_hieu": f.get("nhan_hieu", ""),
        "hang_sx": f.get("maker", ""),
        "chu_so_huu": f.get("chu_so_huu", ""),
        "nuoc_sx": f.get("country", ""),
        "don_vi": qty[1] or "cái",
        "nhan_dien": "",
        "phu_kien": [],
    }
    printed = {"model", "ref", "lot", "sn", "year", "maker", "chu_so_huu", "country", "nhan_hieu"}
    if not item["model"]:
        printed.add("ky_ma_hieu")
    elif item["ky_ma_hieu"]:
        item["ky_ma_hieu"] = ""
    muc = _spec(r["order"], f, MAIN_DEFAULT, printed)
    if muc:
        item["muc"] = muc
    if r["header"] and r["header"] != "Cung cấp bao gồm:":
        item["tieu_de_pk"] = r["header"]
    return item, {"phu_luc": appendix, "header": r["header"], "at": r["at"], "multi": r["multi"], "lines": texts}, r["extra"]


def _acc_item(cell: list[tuple[str, bool]], total: float, unit: str, units: int, index: int) -> tuple[dict, dict]:
    texts = [t for t, _ in cell]
    ten, ghi_chu = _title_split(texts[0] if texts else "")
    rest = texts[1:]
    dong_them = []
    while rest and not _split_line(rest[0]) and not HEADER_LINE.match(rest[0]):
        dong_them.append(rest.pop(0))
    r = _read_fields(rest, False)
    f = r["fields"]
    sn_value = f.get("sn", "")
    appendix = bool(APPENDIX_NOTE.search(sn_value))
    integrated = not sn_value and bool(INTEGRATED.search(texts[0] if texts else "") or MAIN_BODY.match(ten))
    # an SN line, even left blank for the photos to fill, means the row has its own label
    co_tem = "sn" in f and not integrated
    acc = {
        "key": f"a{index}",
        "ten": ten,
        "ghi_chu": ghi_chu,
        "sl_moi_may": _num(total / units) if units else _num(total),
        "don_vi": unit,
        "co_tem": co_tem,
        "cong_thuc": "",
        "ky_ma_hieu": f.get("ky_ma_hieu", ""),
        "ref": f.get("ref", ""),
        "lot": f.get("lot", ""),
        "sn_doc": [] if appendix else _sns(sn_value),
        "tem_src": "draft",
        "model": f.get("model", ""),
        "hang": f.get("maker", ""),
        "nuoc": f.get("country", ""),
        "nam": f.get("year", ""),
    }
    if f.get("chu_so_huu"):
        acc["chu_so_huu"] = f["chu_so_huu"]
    if integrated:
        acc["tich_hop"] = True
    if dong_them:
        acc["dong_them"] = dong_them
    if co_tem:
        acc.update({"truong": list(docgen.FIELD_ORDER), "nhan_dien": ""})
    printed = {"model", "ref", "lot", "sn", "year", "maker", "country", "chu_so_huu"}
    if not acc["model"]:
        printed.add("ky_ma_hieu")
    elif acc["ky_ma_hieu"]:
        acc["ky_ma_hieu"] = ""
    muc = _spec(r["order"], f, ACC_DEFAULT, printed)
    if muc:
        acc["muc"] = muc
    if r["header"]:
        acc["tieu_de_pk"] = r["header"]
    return acc, {"phu_luc": appendix, "header": r["header"], "at": r["at"], "multi": r["multi"], "lines": texts}


def _level(name: str) -> int:
    name = name.lstrip()
    return 3 if name.startswith("+") else 2 if name.startswith(("-", "–")) else 1


def _norm_stt(text: str) -> str:
    text = (text or "").strip().rstrip(".)")
    return re.sub(r"^0+(?=\d)", "", text) if re.fullmatch(r"\d+", text) else text


def _general_rows(rows) -> dict:
    out = {}
    names = {"don_vi": r"đơn\s+vị\s+yêu\s+cầu", "ten_hang": r"tên\s+hàng", "so_luong": r"số\s+lượng", "noi_dung": r"nội\s+dung\s+yêu\s+cầu",
             "dia_diem": r"địa\s+điểm\s+giám\s+định", "thoi_gian": r"thời\s+gian\s+giám\s+định"}
    for row in rows:
        texts = [_text(c) for c in row]
        if len(texts) < 2:
            continue
        label = " ".join(t for t in texts[:-1] if t.strip(" :")).strip()
        for key, pattern in names.items():
            if key not in out and re.match(rf"(?i)\W*{pattern}", label):
                out[key] = texts[-1].strip()
    return out


def _appendix_blocks(blocks: list, start: int) -> list[dict]:
    out = []
    for b in blocks[start + 1:]:
        if b[0] == "p":
            text = " ".join(b[1]).strip()
            if not out or out[-1]["table"] is not None:
                out.append({"title": text, "code": "", "table": None, "_start": b[1][0].p})
            elif not out[-1]["code"]:
                out[-1]["code"] = text
        else:
            if not out:
                tc = next((c.tc for r in b[1] for c in r if c.tc is not None), None)
                out.append({"title": "", "code": "", "table": None,
                            "_start": next(tc.iterancestors(qn("w:tbl")), None) if tc is not None else None})
            slots, where = {}, out[-1].setdefault("_cells", {})
            for row in b[1]:
                cells = [_text(c) for c in row]
                for k in range(0, len(cells) - 1, 2):
                    if re.fullmatch(r"\d+", cells[k].strip()):
                        slots[int(cells[k])] = cells[k + 1].strip()
                        where[int(cells[k])] = getattr(row[k + 1], "tc", None)
            if out[-1]["table"] is None:
                out[-1]["table"] = slots
            else:
                out[-1]["table"].update(slots)
    for entry in out:
        slots = entry.pop("table") or {}
        size = max(slots, default=0)
        entry["slots"] = [slots.get(n, "") for n in range(1, size + 1)]
    return out


def _tokens(text) -> set:
    return {t for t in re.findall(r"[0-9a-zà-ỹđ]+", nfc(text).lower()) if len(t) > 1 or t.isdigit()}


def _similar(a, b) -> float:
    ta, tb = _tokens(a), _tokens(b)
    return len(ta & tb) / len(ta | tb) if ta and tb else 0.0


def _near(a, b) -> float:
    """Name likeness for aligning rows: token overlap, or one name contained in the other ("AST" in "AST / REF: 60045")."""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return max(len(ta & tb) / len(ta | tb), 0.6 * len(ta & tb) / min(len(ta), len(tb)))


