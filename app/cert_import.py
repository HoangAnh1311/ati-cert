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


def parse(data, locs: Optional[dict] = None) -> dict:
    """Read a draft certificate into {"info", "groups", "warnings", "appendix"}; every group is
    {"stt", "units", "item", "overrides"} like app.main's request import, with item fields as docgen prints them.
    data: .docx bytes or a w:body element. locs (a dict, filled in): where each row's lines and the appendix serial
    cells are in that body – {"groups": [{"main": meta, "accs": {key: meta}}], "appendix": [{slot number: w:tc}]}, meta =
    {"lines": [Line], "at": {field: Line}, "multi": {fields printed on several lines}, "phu_luc": bool}."""
    blocks = _blocks(data)
    if locs is not None:
        locs.update(groups=[], appendix=[])
    info: dict = {}
    warnings: list[str] = []
    result = None
    general_done = False
    appendix_at = None
    for i, b in enumerate(blocks):
        if b[0] == "p":
            text = " ".join(b[1])
            if appendix_at is None and APPENDIX.match(text):
                appendix_at = i
                break
            m = re.match(r"(?i)^\s*số\s*[:：]\s*(.*)$", text)
            if m and "so" not in info and result is None:
                info["so"] = m.group(1).strip()
                continue
            m = re.match(r"(?i)^\s*ngày\s*[:：]\s*(.*)$", text)
            if m and "ngay" not in info and result is None:
                info["ngay"] = m.group(1).strip()
                continue
            m = re.match(r"(?i)^\s*theo\s+yêu\s+cầu\s+của\s+(.+?),\s*chúng\s+tôi", text)
            if m:
                info["_cong_ty"] = m.group(1).strip()
                continue
            body = re.sub(r"^\s*\d+\s*[.)]\s*", "", text)
            m = re.match(r"(?i)^bao\s+bì\s*[:：]\s*(.*)$", body)
            if m:
                info["bao_bi"] = m.group(1).strip()
                continue
            m = re.match(r"(?i)^tình\s+trạng\s*[:：]\s*(.*)$", body)
            if m and result is not None:
                info["tinh_trang"] = m.group(1).strip()
                continue
            if re.match(r"(?i)^số\s+lượng,\s*chủng\s+loại", body) and result is None:
                info["de_muc_kq"] = body.strip()
            continue
        rows = b[1]
        layout = _result_table(rows)
        if layout and result is None:
            result = (rows, layout)
            if locs is not None:
                locs["result"] = result
            continue
        if any(re.search(r"(?i)giám\s+định\s+viên", _text(c)) for row in rows for c in row):
            for cell in rows[0]:
                texts = [t for t, _ in cell]
                if texts and re.search(r"(?i)giám\s+định\s+viên", texts[0]) and len(texts) > 1:
                    info["gdv"] = texts[-1]
                elif texts and re.fullmatch(r"(?i)\W*giám\s+đốc\W*", texts[0]) and len(texts) > 1:
                    info["giam_doc"] = texts[-1]
            continue
        if locs is not None and result is None:
            for row in rows:
                if "so_luong" in _general_rows([row]):
                    locs.setdefault("count", row[-1].tc)
        for key, value in _general_rows(rows).items():
            info.setdefault(key, value)
        general_done = True
    if result is None:
        raise ValueError("không thấy bảng kết quả “Tên hàng, chủng loại | Số lượng” trong chứng thư")

    rows, layout = result
    groups: list[dict] = []
    marked: list[tuple[int, str, dict]] = []
    has_stt = layout["stt"] is not None or layout["ref_stt"] is not None
    for row in rows[layout["header"] + 1:]:
        if not any(row):
            continue
        cells = row if len(row) == layout["n"] else ([[]] * (layout["n"] - len(row)) + row if len(row) < layout["n"] else row[-layout["n"]:])
        name_cell = cells[layout["name"]] if len(cells) > layout["name"] else []
        qty_text = _text(cells[-1])
        if not name_cell:
            continue
        stt = _text(cells[layout["stt"]]) if layout["stt"] is not None else ""
        ref_stt = _text(cells[layout["ref_stt"]]) if layout["ref_stt"] is not None else ""
        starts = bool(stt.strip() or ref_stt.strip()) if has_stt else (not groups or name_cell[0][1])
        if starts:
            total, unit = _qty(qty_text)
            units = max(1, int(round(total))) if total else 1
            if total and not float(total).is_integer():
                warnings.append(f"Danh mục {len(groups) + 1:02d}: số lượng máy chính “{qty_text}” không phải số nguyên.")
            item, meta, extra = _main_item(name_cell, (total, unit))
            group = {"stt": _norm_stt(ref_stt or stt) or str(len(groups) + 1), "units": units, "item": item, "overrides": {}}
            if locs is not None:
                locs["groups"].append({"main": meta, "accs": {}})
            if meta["phu_luc"]:
                group["overrides"]["main"] = {"phu_luc": True}
                marked.append((len(groups), "main", group))
            groups.append(group)
            continue
        if not groups:
            warnings.append(f"Bỏ qua dòng “{name_cell[0][0]}” nằm trước danh mục đầu tiên.")
            continue
        group = groups[-1]
        total, unit = _qty(qty_text)
        acc, meta = _acc_item(name_cell, total, unit, group["units"], len(group["item"]["phu_kien"]) + 1)
        group["item"]["phu_kien"].append(acc)
        if locs is not None:
            locs["groups"][-1]["accs"][acc["key"]] = meta
        if meta["phu_luc"]:
            group["overrides"][acc["key"]] = {"phu_luc": True}
            marked.append((len(groups) - 1, acc["key"], group))

    appendix = _appendix_blocks(blocks, appendix_at) if appendix_at is not None else []
    cells = [entry.pop("_cells", {}) for entry in appendix]
    starts = [entry.pop("_start") for entry in appendix]
    if locs is not None:
        locs["appendix"] = cells
        locs["appendix_starts"] = starts
        locs["appendix_heading"] = appendix_at is not None
    _attach_appendix(groups, marked, appendix, warnings)
    for group in groups:
        phu_kien = group["item"]["phu_kien"]
        for k, acc in enumerate(phu_kien):
            nxt = phu_kien[k + 1] if k + 1 < len(phu_kien) else None
            if acc.get("tieu_de_pk") and not (nxt and _level(nxt["ten"]) > _level(acc["ten"])):
                warnings.append(f"“{acc['ten']}”: ghi “{acc['tieu_de_pk']}” nhưng các dòng sau không có gạch đầu dòng – giữ nguyên cấp.")
            if acc.get("tieu_de_pk") == "Cung cấp bao gồm:":
                del acc["tieu_de_pk"]

    company = info.pop("_cong_ty", "")
    if company and company != info.get("don_vi", ""):
        info["cong_ty_yc"] = company
    if nfc(info.get("so_luong", "")) == docgen._qty(len(groups), "danh mục"):
        info["so_luong"] = ""
    return {"kind": "draft", "info": {k: v for k, v in info.items() if not k.startswith("_")}, "groups": groups,
            "warnings": warnings, "appendix": appendix}


def _attach_appendix(groups, marked, appendix, warnings) -> None:
    """Appendix blocks belong to the rows whose SN reads "See the attached appendix", in document order; when the counts
    disagree each block goes to the marked row whose name it resembles most."""
    if not marked and not appendix:
        return
    names = []
    for gi, key, group in marked:
        item = group["item"]
        names.append(item["ten_hang"] if key == "main" else next(a["ten"] for a in item["phu_kien"] if a["key"] == key))
    pairs = list(zip(range(len(marked)), range(len(appendix))))
    if len(marked) != len(appendix):
        warnings.append(f"Có {len(marked)} dòng ghi SN “xem phụ lục” nhưng phụ lục có {len(appendix)} bảng – ghép theo tên.")
        pairs, used = [], set()
        for b, entry in enumerate(appendix):
            title = re.sub(r"^\s*[\d.]+\s*", "", entry["title"])
            best = max(((_similar(title, n), m) for m, n in enumerate(names) if m not in used), default=(0, None))
            if best[1] is not None and best[0] > 0.3:
                used.add(best[1])
                pairs.append((best[1], b))
    for m, b in pairs:
        gi, key, group = marked[m]
        slots = appendix[b]["slots"]
        target = group["item"] if key == "main" else next(a for a in group["item"]["phu_kien"] if a["key"] == key)
        target["sn_doc"] = [s for s in slots if s]
        filled = len(slots) - next((k for k, s in enumerate(reversed(slots)) if s), len(slots))
        if any(not s for s in slots[:filled]):
            target["sn_slots"] = slots[:filled]
        appendix[b]["row"] = {"group": gi, "key": key}
        title = re.sub(r"^\s*[\d.]+\s*", "", appendix[b]["title"])
        if title and _similar(title, names[m]) < 0.3:
            warnings.append(f"Phụ lục “{appendix[b]['title']}” được ghép với dòng “{names[m]}” theo thứ tự – kiểm tra lại.")
        code = appendix[b]["code"]
        values = [target.get(k) for k in ("model", "ky_ma_hieu", "ref")]
        hit = _split_line(code) if code else None
        if hit and hit[2] and not any(_code_key(hit[2]) == _code_key(v) for v in values if v):
            warnings.append(f"Phụ lục “{appendix[b]['title']}” ghi “{code}”, dòng chứng thư ghi khác – kiểm tra lại.")


# ---------- comparison ----------

def fold(text) -> str:
    """Case, spacing and diacritics folded: "Japan" -> "japan"."""
    text = unicodedata.normalize("NFD", nfc(text).replace("đ", "d").replace("Đ", "D"))
    text = "".join(c for c in text if unicodedata.category(c) != "Mn").lower()
    return re.sub(r"\s+", " ", re.sub(r"[^0-9a-z]+", " ", text)).strip()


def _code_key(text) -> str:
    return re.sub(r"[^0-9A-Z]", "", fold(text).upper())


def _look(text) -> str:
    return _code_key(text).translate(LOOKALIKE)


COUNTRY_ALIASES = {"my": "hoa ky", "usa": "hoa ky", "us": "hoa ky", "hoa ky": "hoa ky", "nhat": "nhat ban", "han": "han quoc",
                   "korea": "han quoc", "south korea": "han quoc", "uk": "anh", "england": "anh", "trung hoa": "trung quoc"}


def _country(text) -> str:
    parts = [p for p in re.split(r"[/;,]|\bhoặc\b", nfc(text)) if p.strip()]
    keys = []
    for p in parts:
        key = fold(vision._normalize_country(p.strip()))
        keys.append(COUNTRY_ALIASES.get(key, key))
    return "/".join(sorted(keys))


def to_number(value) -> Optional[float]:
    """'01' -> 1, '1,25' -> 1.25, 2 -> 2.0; None when it is no number."""
    if isinstance(value, (int, float)):
        return float(value)
    m = re.match(r"^\s*0*(\d+(?:[.,]\d+)?)", nfc(value))
    return float(m.group(1).replace(",", ".")) if m else None


def same_value(field: str, a, b, strict: bool = False) -> Optional[str]:
    """None when equal after normalisation, else "wrong" or (strict, codes only) "lookalike"."""
    if field in ("qty", "units"):
        x, y = to_number(a), to_number(b)
        return None if x is not None and y is not None and abs(x - y) < 1e-6 else "wrong"
    if field in ("model", "ref", "ky_ma_hieu", "lot", "code"):
        ka, kb = _code_key(a), _code_key(b)
        if ka == kb:
            return None
        sa, sb = {_code_key(v) for v in re.split(r"[;,]", nfc(a))}, {_code_key(v) for v in re.split(r"[;,]", nfc(b))}
        if sa - {""} == sb - {""}:
            return None
        if _look(a) == _look(b):
            return "lookalike" if strict else None
        return "wrong"
    if field in ("maker", "chu_so_huu"):
        if fold(a) == fold(b) or docgen._same(a, b, "maker"):
            return None
        sa, sb = docgen.short_brand(a), docgen.short_brand(b)
        if sa and fold(sa) == fold(sb):
            return None
        if field == "chu_so_huu" and fold(docgen._owner(a)) == fold(docgen._owner(b)):
            return None
        return "wrong"
    if field == "country":
        return None if _country(a) == _country(b) else "wrong"
    if field == "don_vi":
        return None if fold(a) == fold(b) else "wrong"
    if field == "name":
        fa, fb = fold(a), fold(b)
        return None if fa == fb or fa.replace(" ", "") == fb.replace(" ", "") else "wrong"
    return None if fold(a) == fold(b) else "wrong"


MAIN_FIELDS = [("ten_hang", "name", "Tên hàng"), ("model", "model", "Model / chủng loại"), ("ky_ma_hieu", "ky_ma_hieu", "Ký mã hiệu"),
               ("ref", "ref", "REF / mã sản phẩm"), ("lot", "lot", "LOT"), ("hang_sx", "maker", "Hãng sản xuất"),
               ("chu_so_huu", "chu_so_huu", "Chủ sở hữu"), ("nuoc_sx", "country", "Nước sản xuất"), ("units", "units", "Số lượng"),
               ("don_vi", "don_vi", "Đơn vị tính")]
ACC_FIELDS = [("ten", "name", "Tên"), ("qty", "qty", "Số lượng"), ("don_vi", "don_vi", "Đơn vị tính"), ("model", "model", "Model"),
              ("ky_ma_hieu", "ky_ma_hieu", "Ký mã hiệu"), ("ref", "ref", "REF"), ("lot", "lot", "LOT"), ("hang", "maker", "Hãng"),
              ("nuoc", "country", "Nước sản xuất"), ("level", "level", "Cấp (mục con)")]


def _acc_value(acc: dict, key: str, units) -> str:
    if key == "qty":
        total = (to_number(units) or 0) * (to_number(acc.get("sl_moi_may")) or 0)
        return f"{_num(total)}"
    if key == "level":
        return str(_level(acc.get("ten") or ""))
    if key == "ten":
        name = (acc.get("ten") or "").lstrip("-+–• ").strip()
        return f"{name} ({acc['ghi_chu']})" if (acc.get("ghi_chu") or "").strip() else name
    value = acc.get(key)
    if not value:
        value = (acc.get("_doc") or {}).get(key, "")
    return nfc(value).strip()


def _main_value(group: dict, key: str) -> str:
    item = group.get("item") or {}
    if key == "units":
        return f"{_num(to_number(group.get('units')) or 0)}"
    return nfc(item.get(key)).strip()


def _codes_of(item: dict) -> set:
    out = set()
    for part in [item, *(item.get("phu_kien") or [])]:
        for f in ("model", "ref", "ky_ma_hieu"):
            for v in re.split(r"[;,]", nfc(part.get(f))):
                if len(_code_key(v)) >= 3:
                    out.add(_code_key(v))
    return out


def _group_score(a: dict, b: dict) -> float:
    ia, ib = a.get("item") or {}, b.get("item") or {}
    main = 0.0
    for f in ("model", "ky_ma_hieu", "ref"):
        for g in ("model", "ky_ma_hieu", "ref"):
            if ia.get(f) and ib.get(g) and _code_key(ia[f]) == _code_key(ib[g]):
                main = 1.0
    ca, cb = _codes_of(ia), _codes_of(ib)
    codes = len(ca & cb) / len(ca | cb) if ca and cb else 0.0
    return 2 * main + codes + _similar(ia.get("ten_hang"), ib.get("ten_hang")) + 0.2 * (to_number(a.get("units")) == to_number(b.get("units")))


def _acc_score(a: dict, b: dict) -> float:
    name = _near(_acc_value(a, "ten", 1), _acc_value(b, "ten", 1))
    bare = _near((a.get("ten") or "").lstrip("-+– "), (b.get("ten") or "").lstrip("-+– "))
    code = any(a.get(f) and b.get(g) and _code_key(a[f]) == _code_key(b[g]) for f in ("model", "ref", "ky_ma_hieu") for g in ("model", "ref", "ky_ma_hieu"))
    return max(name, bare) + (1.0 if code else 0.0)


def _align(xs: list, ys: list, score, threshold: float) -> list[tuple[Optional[int], Optional[int]]]:
    """Order-keeping alignment (Needleman-Wunsch, gaps free) of two lists by a similarity score."""
    n, m = len(xs), len(ys)
    s = [[score(x, y) for y in ys] for x in xs]
    best = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            take = best[i + 1][j + 1] + s[i][j] if s[i][j] >= threshold else -1
            best[i][j] = max(take, best[i + 1][j], best[i][j + 1])
    out, i, j = [], 0, 0
    while i < n and j < m:
        if s[i][j] >= threshold and best[i][j] == best[i + 1][j + 1] + s[i][j]:
            out.append((i, j))
            i, j = i + 1, j + 1
        elif best[i][j] == best[i + 1][j]:
            out.append((i, None))
            i += 1
        else:
            out.append((None, j))
            j += 1
    out += [(k, None) for k in range(i, n)] + [(None, k) for k in range(j, m)]
    return out


def _match_groups(req: list, draft: list) -> list[tuple[Optional[int], Optional[int]]]:
    """Request ↔ draft devices by content (order may differ between the files)."""
    cand = sorted(((_group_score(r, d), i, j) for i, r in enumerate(req) for j, d in enumerate(draft)), reverse=True)
    used_r, used_d, pairs = set(), set(), []
    for sc, i, j in cand:
        if sc < 0.5 or i in used_r or j in used_d:
            continue
        used_r.add(i)
        used_d.add(j)
        pairs.append((i, j))
    pairs += [(None, j) for j in range(len(draft)) if j not in used_d]
    pairs += [(i, None) for i in range(len(req)) if i not in used_r]
    return sorted(pairs, key=lambda p: (p[1] if p[1] is not None else 1e9, p[0] if p[0] is not None else 0))


class _Text:
    def __init__(self, text: str):
        self.fold = fold(text)
        self.codes = _code_key(text)
        self.look = self.codes.translate(LOOKALIKE)

    def has(self, field: str, value: str) -> bool:
        if field in ("qty", "units", "level", "don_vi"):
            return True
        if field in ("model", "ref", "ky_ma_hieu", "lot", "sn"):
            parts = [p for p in re.split(r"[;,]", nfc(value)) if _code_key(p)]
            return bool(parts) and all(_code_key(p) in self.codes or _look(p) in self.look for p in parts)
        if field == "country":
            return any(fold(x) in self.fold for x in {value, vision._normalize_country(value)} if fold(x)) or bool(
                {k for k, v in COUNTRY_ALIASES.items() if v == _country(value)} & set(self.fold.split()))
        if field in ("maker", "chu_so_huu"):
            brand = fold(docgen.short_brand(value) or value)
            return bool(brand) and brand in self.fold
        tokens = [t for t in fold(value).split() if len(t) > 1]
        return bool(tokens) and sum(t in self.fold for t in tokens) / len(tokens) >= 0.7


CODE_FIELDS = {"model", "ky_ma_hieu", "ref"}


def compare(request: dict, draft: dict, request_text: Optional[str] = None, strict: bool = False) -> dict:
    """Field-by-field differences between an AI reading of a request and the draft certificate (the truth).
    request / draft: {"groups": [{"units", "item", "stt"?}], "info"?: {...}} as the import returns them (accessory
    "_doc" values count as read). request_text: the request's raw text (to tell "the request never says it" apart).
    Returns {"diffs": [...], "summary": {...}, "map": [{"draft": j, "request": i, "acc": {draft key: request key}}]}."""
    req_groups, draft_groups = request.get("groups") or [], draft.get("groups") or []
    text = _Text(request_text) if request_text is not None else None
    diffs, mapping = [], []

    def add(**d):
        probe = d.pop("_field", d["field"])
        value = d.pop("_value", d.get("draft"))
        if text is not None and d["type"] in ("wrong", "missing", "missing_row", "wrong_field") and value:
            d["absent"] = not text.has(probe, value)
        diffs.append(d)

    r_info, d_info = request.get("info") or {}, draft.get("info") or {}
    a, b = nfc(r_info.get("don_vi")).strip(), nfc(d_info.get("don_vi")).strip()
    if a and b and fold(a) != fold(b):
        add(group=None, row="Thông tin chung", acc=None, field="don_vi", label="Đơn vị yêu cầu", ai=a, draft=b, type="wrong", _field="name")

    for i, j in _match_groups(req_groups, draft_groups):
        if j is None:
            g = req_groups[i]
            # a device the request lists but this draft does not: the request covers more than one certificate
            add(group=None, row=f"Yêu cầu STT {g.get('stt') or i + 1}", acc=None, field="row", label="Danh mục",
                ai=(g.get("item") or {}).get("ten_hang", ""), draft="", type="extra_row", outside=True)
            continue
        dg = draft_groups[j]
        di = dg.get("item") or {}
        where = f"Danh mục {j + 1:02d}"
        if i is None:
            codes = "; ".join(v for v in (di.get("model"), di.get("ky_ma_hieu"), di.get("ref")) if v)
            add(group=j, row=f"{where} · máy chính", acc=None, field="row", label="Danh mục", ai="", draft=di.get("ten_hang", ""),
                type="missing_row", _field="model" if codes else "ten_hang", _value=codes or di.get("ten_hang", ""))
            continue
        rg = req_groups[i]
        ri_ = rg.get("item") or {}
        entry = {"draft": j, "request": i, "acc": {}}
        mapping.append(entry)
        row = []
        for key, field, label in MAIN_FIELDS:
            _field_diff(row, j, f"{where} · máy chính", None, key, field, label, _main_value(rg, key), _main_value(dg, key), strict)
        _codes_reconcile(row, MAIN_FIELDS, di)
        _sn_diff(row, j, f"{where} · máy chính", None, ri_.get("sn_doc"), di.get("sn_doc"))
        for d in row:
            add(**d)
        r_acc, d_acc = ri_.get("phu_kien") or [], di.get("phu_kien") or []
        for x, y in _align(r_acc, d_acc, _acc_score, 0.34):
            if y is None:
                acc = r_acc[x]
                add(group=j, row=f"{where} · {_acc_value(acc, 'ten', 1)}", acc=None, field="row", label="Thiết bị đi kèm",
                    ai=_acc_value(acc, "ten", 1), draft="", type="extra_row")
                continue
            acc = d_acc[y]
            name = f"{where} · {_acc_value(acc, 'ten', 1)}"
            if x is None:
                add(group=j, row=name, acc=acc.get("key"), field="row", label="Thiết bị đi kèm", ai="",
                    draft=_acc_value(acc, "ten", 1), type="missing_row", _field="ten", _value=(acc.get("ten") or "").lstrip("-+–• "))
                continue
            entry["acc"][acc.get("key")] = r_acc[x].get("key")
            row = []
            for key, field, label in ACC_FIELDS:
                a, b = _acc_value(r_acc[x], key, rg.get("units")), _acc_value(acc, key, dg.get("units"))
                if key == "ten":
                    _name_diff(row, j, name, acc.get("key"), r_acc[x], acc)
                    continue
                _field_diff(row, j, name, acc.get("key"), key, field, label, a, b, strict)
            _codes_reconcile(row, ACC_FIELDS, acc)
            _sn_diff(row, j, name, acc.get("key"), r_acc[x].get("sn_doc"), acc.get("sn_doc"))
            for d in row:
                add(**d)

    counted = [d for d in diffs if not d.get("absent") and not d.get("outside") and d["type"] not in ("lookalike", "extra")]
    by_type, by_field = {}, {}
    for d in counted:
        by_type[d["type"]] = by_type.get(d["type"], 0) + 1
        by_field[d["field"]] = by_field.get(d["field"], 0) + 1
    summary = {"errors": len(counted), "absent": sum(1 for d in diffs if d.get("absent")), "extra": sum(1 for d in diffs if d["type"] == "extra"),
               "outside": sum(1 for d in diffs if d.get("outside")), "by_type": by_type, "by_field": by_field,
               "draft_groups": len(draft_groups), "request_groups": len(req_groups),
               "draft_rows": sum(1 + len((g.get("item") or {}).get("phu_kien") or []) for g in draft_groups)}
    return {"diffs": diffs, "summary": summary, "map": mapping}


def _field_diff(out, group, row, acc, key, field, label, a, b, strict) -> None:
    base = {"group": group, "row": row, "acc": acc, "field": key, "label": label, "ai": a, "draft": b, "_field": field}
    if not a and not b:
        return
    if field == "level":
        if a != b:
            out.append({**base, "type": "wrong"})
        return
    if not b:
        if field not in ("name", "qty", "units", "don_vi"):
            out.append({**base, "draft": "", "type": "extra"})
        return
    if not a:
        out.append({**base, "ai": "", "type": "missing"})
        return
    kind = same_value(field, a, b, strict)
    if kind:
        out.append({**base, "type": kind})


def _codes_reconcile(row: list, fields, draft_part: dict) -> None:
    """A code the draft has under one label (REF) that the AI put under another (model / product code) is one
    "wrong_field" difference, not a missing REF plus extra model and product code."""
    labels = {k: lab for k, _, lab in fields}
    for d in [d for d in row if d["field"] in CODE_FIELDS and d["type"] in ("missing", "wrong") and d["draft"]]:
        hits = [e for e in row if e is not d and e["field"] in CODE_FIELDS and e["type"] in ("extra", "wrong") and e["ai"]
                and same_value("code", e["ai"], d["draft"]) is None]
        if not hits:
            continue
        where = hits[0]["field"]
        d.update(type="wrong_field", ai=f"{labels.get(where, where)}: {hits[0]['ai']}")
        for e in hits:
            if e["type"] == "extra":
                row.remove(e)
            else:
                e["ai_moved"] = True
    known = [draft_part.get(f) for f in CODE_FIELDS if draft_part.get(f)]
    for d in [d for d in row if d["type"] == "extra" and d["field"] in CODE_FIELDS]:
        if any(same_value("code", d["ai"], v) is None for v in known):
            row.remove(d)  # the same code the draft prints under another label
            continue
        twins = [e for e in row if e is not d and e["field"] in CODE_FIELDS and e["type"] == "extra" and same_value("code", e["ai"], d["ai"]) is None]
        for e in twins:
            row.remove(e)


def _paren(text: str) -> tuple[str, str]:
    core = re.sub(r"\s*\([^()]*\)\s*", " ", text).strip()
    notes = "; ".join(m.strip() for m in re.findall(r"\(([^()]*)\)", text) if m.strip())
    return core, notes


def _name_diff(out, group, row, acc_key, ai_acc, draft_acc) -> None:
    """Accessory name: the name itself, then the note in brackets ("Supplied with the main unit") as its own field."""
    a, b = _acc_value(ai_acc, "ten", 1), _acc_value(draft_acc, "ten", 1)
    if same_value("name", a, b) is None:
        return
    (ca, na), (cb, nb) = _paren(a), _paren(b)
    base = {"group": group, "row": row, "acc": acc_key}
    if same_value("name", ca, cb) is not None:
        out.append({**base, "field": "ten", "label": "Tên", "ai": a, "draft": b, "type": "wrong", "_field": "name", "_value": cb})
        return
    if same_value("name", na, nb) is None:
        return
    codes = {_code_key(_acc_value(ai_acc, f, 1)) for f in CODE_FIELDS} - {""}
    if not na and _code_key(nb) in codes:
        return  # "(LIG-101)" in the draft name, the AI kept it as the code
    out.append({**base, "field": "ghi_chu", "label": "Ghi chú trong ngoặc", "ai": na, "draft": nb,
                "type": "missing" if not na else "extra" if not nb else "wrong", "_field": "name", "_value": nb})


def _sn_diff(out, group, row, acc, ai, draft) -> None:
    ai = [s for s in ai or [] if (s or "").strip()]
    draft = [s for s in draft or [] if (s or "").strip()]
    if not ai and not draft:
        return
    have, want = {_look(s) for s in ai}, {_look(s) for s in draft}
    missing = [s for s in draft if _look(s) not in have]
    extra = [s for s in ai if _look(s) not in want]
    base = {"group": group, "row": row, "acc": acc, "field": "sn_doc", "label": "SN", "_field": "sn"}
    if not ai:
        out.append({**base, "ai": "", "draft": "; ".join(draft), "type": "missing"})
    elif missing or extra:
        out.append({**base, "ai": "; ".join(extra) or "; ".join(ai), "draft": "; ".join(missing) or "; ".join(draft),
                    "type": "wrong" if missing and extra else "missing" if missing else "extra"})


# ---------- pairing files ----------

def pair_score(request_text: str, draft: dict) -> float:
    """Share of the draft's device identifiers (model / REF / product code codes, then device names and the requesting
    company) that occur in a request's raw text: ~1 for the request the draft was written from, ~0 for another one."""
    text = _Text(request_text or "")
    codes, names = set(), []
    for g in draft.get("groups") or []:
        item = g.get("item") or {}
        codes |= {c for c in _codes_of(item) if len(c) >= 4}
        names.append(item.get("ten_hang") or "")
        names += [(a.get("ten") or "").lstrip("-+– ") for a in item.get("phu_kien") or []]
    code_hit = sum(c in text.codes or c.translate(LOOKALIKE) in text.look for c in codes) / len(codes) if codes else None
    tokens = [t for n in names for t in fold(n).split() if len(t) > 2]
    words = set(text.fold.split())
    name_hit = sum(t in words for t in tokens) / len(tokens) if tokens else 0.0
    return round(name_hit if code_hit is None else 0.7 * code_hit + 0.3 * name_hit, 3)


def cert_text(groups: list) -> str:
    """Plain text of a certificate's devices (names and codes), to score it against a draft like a request text."""
    out = []
    for g in groups or []:
        item = g.get("item") or {}
        for part in [item, *(item.get("phu_kien") or [])]:
            out += [nfc(part.get(k)) for k in ("ten_hang", "ten", "model", "ref", "ky_ma_hieu", "lot") if part.get(k)]
            out += list(part.get("sn_doc") or [])
    return "\n".join(out)


def plan_pairs(scores: list[list[float]], low: float = 0.35, margin: float = 0.15) -> dict:
    """scores[r][d]: request r vs draft d. Pairs each draft with its best request; "ambiguous" when a best score is low,
    a runner-up is close, or two drafts want the same request."""
    pairs, ambiguous, taken = [], False, {}
    n_req = len(scores)
    n_draft = len(scores[0]) if scores else 0
    for d in range(n_draft):
        col = sorted(((scores[r][d], r) for r in range(n_req)), reverse=True)
        if not col:
            continue
        best, r = col[0]
        second = col[1][0] if len(col) > 1 else 0.0
        if best < low:
            ambiguous = ambiguous or best > 0.1
            continue
        if best - second < margin:
            ambiguous = True
        if r in taken:
            ambiguous = True
            continue
        taken[r] = d
        pairs.append({"request": r, "draft": d, "score": best})
    return {"pairs": pairs, "ambiguous": ambiguous}


# ---------- pair records ----------

def _ensure() -> None:
    DOC_DIR.mkdir(parents=True, exist_ok=True)


def _write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    tmp.replace(path)


def save_doc(kind: str, filename: str, lines: list[str], **extra) -> str:
    _ensure()
    doc_id = uuid.uuid4().hex[:12]
    _write(DOC_DIR / f"{doc_id}.json", {"id": doc_id, "kind": kind, "filename": filename, "at": time.time(), "lines": lines, **extra})
    return doc_id


def load_doc(doc_id) -> Optional[dict]:
    if not isinstance(doc_id, str) or not re.fullmatch(r"[0-9a-f]{12}", doc_id):
        return None
    try:
        return json.loads((DOC_DIR / f"{doc_id}.json").read_text())
    except (OSError, ValueError):
        return None


def save_pair(cert_id: str, request: dict, draft: dict, result: dict) -> str:
    _ensure()
    pair_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    folder = PAIR_DIR / pair_id
    folder.mkdir()
    _write(folder / "pair.json", {"id": pair_id, "at": time.time(), "cert": cert_id, "request": request, "draft": draft, **result})
    return pair_id


def purge_pairs(days: Optional[int] = None) -> int:
    """Remove pair records and per-file records older than the retention period."""
    if not PAIR_DIR.exists():
        return 0
    cutoff = time.time() - (config.RETENTION_DAYS if days is None else days) * 86400
    removed = 0
    for path in list(DOC_DIR.glob("*.json")) if DOC_DIR.exists() else []:
        if path.stat().st_mtime < cutoff:
            path.unlink(missing_ok=True)
            removed += 1
    for folder in PAIR_DIR.iterdir():
        if folder.is_dir() and folder != DOC_DIR and folder.stat().st_mtime < cutoff:
            for f in folder.iterdir():
                f.unlink(missing_ok=True)
            folder.rmdir()
            removed += 1
    return removed


class Recorder(httpx.AsyncBaseTransport):
    """HTTP transport that keeps a copy of every streamed response body, so the raw LLM answer of a request import can
    be saved with the pair without touching request_import."""

    def __init__(self):
        self.inner = httpx.AsyncHTTPTransport()
        self.bodies: list[bytearray] = []

    async def handle_async_request(self, request):
        resp = await self.inner.handle_async_request(request)
        buf = bytearray()
        self.bodies.append(buf)
        stream = resp.stream

        class Tee(httpx.AsyncByteStream):
            async def __aiter__(self):
                async for chunk in stream:
                    if len(buf) < 4_000_000:
                        buf.extend(chunk)
                    yield chunk

            async def aclose(self):
                await stream.aclose()

        return httpx.Response(resp.status_code, headers=resp.headers, stream=Tee(), extensions=resp.extensions, request=request)

    async def aclose(self):
        await self.inner.aclose()

    def answer(self) -> str:
        """Content of the last streamed chat completion (the attempt whose JSON was used)."""
        for body in reversed(self.bodies):
            parts = []
            for raw in body.decode("utf-8", "replace").splitlines():
                if not raw.startswith("data:") or raw[5:].strip() == "[DONE]":
                    continue
                try:
                    choice = (json.loads(raw[5:]).get("choices") or [{}])[0]
                except ValueError:
                    continue
                parts.append((choice.get("delta") or {}).get("content") or "")
            if parts:
                return "".join(parts)
        return ""


def text_lines(data: bytes) -> list[str]:
    from . import request_import
    return [line["text"] for line in request_import.docx_lines(data)]
