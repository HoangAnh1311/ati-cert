"""Extract certificate data from a customer's inspection-request / technical-offer .docx (or legacy .doc).

Every company formats these documents differently, so the document is flattened to
plain text (tables kept as `|`-separated rows) and an LLM maps it onto a fixed schema.
"""
import asyncio
import json
import logging
import re
import shutil
import subprocess
import tempfile
import unicodedata
from io import BytesIO
from pathlib import Path
from typing import Optional

import httpx
from docx import Document
from docx.oxml.ns import qn

from . import config, docgen, vision

log = logging.getLogger("gskt")

MAX_CELL_CHARS = 600
MAX_REFERENCE_CHARS = 80

PROMPT = """Bạn là giám định viên. Dưới đây là nội dung file Word yêu cầu giám định / bảng chào đáp ứng kỹ thuật của một công ty.
Mỗi công ty trình bày khác nhau. Hãy trích xuất thông tin cần cho CHỨNG THƯ GIÁM ĐỊNH.

Quy tắc:
- Nếu tài liệu có 2 cột "yêu cầu" (E-HSMT) và "chào/đáp ứng" (E-HSDT), LUÔN lấy giá trị ở cột chào/đáp ứng (hàng thực tế được cung cấp).
- Mỗi danh mục là một thiết bị chính có STT riêng (ví dụ STT 12, 41).
- ten_hang: tên thiết bị chính (dòng đầu). mo_ta: dòng mô tả trong ngoặc ngay sau tên (bỏ dấu ngoặc), ví dụ "Máy siêu âm kèm phụ kiện" hoặc "Tên thương mại: ...".
- so_luong: số lượng của danh mục (ví dụ "Số lượng: 03 cái" -> 3, "Số lượng: 02 Hệ thống" -> 2). don_vi: đơn vị tính đó (cái, máy, Hệ thống...).
- phu_kien: lấy ĐẦY ĐỦ, THEO ĐÚNG THỨ TỰ mọi mục trong phần CẤU HÌNH / "trong đó đã bao gồm", kể cả dòng "Máy chính ..." và các dòng có thông số trong tên.
  KHÔNG lấy thông số kỹ thuật, yêu cầu chung, bảo hành.
- ten: giữ nguyên tên kèm thông số (ví dụ "Đầu dò convex 3.5MHz", "Máy chính màn hình 21.5 inch"), chỉ bỏ phần số lượng ": 01 cái" và cụm trong ngoặc.
- ghi_chu: cụm trong ngoặc như "Tích hợp theo máy chính", "Đi kèm theo máy chính", "Mua ngoài tại Việt Nam" (bỏ dấu ngoặc, để trống nếu không có).
- Mỗi dòng tài liệu có mã [Lnn]. dong: số nn của dòng chứa mục đó trong phần CẤU HÌNH (không phải dòng ở phần thông số kỹ thuật).
- sl: con số ghi ngay sau tên mục đó ("Đầu đo: 02 cái" -> 2). KHÔNG tự nhân các cấp.
- thuoc: nếu mục nằm trong một mục "..., mỗi máy bao gồm:" / "mỗi bộ gồm:", ghi nguyên văn tên mục cha đó; không thì để trống.
- CHỈ lấy các mục trong phần CẤU HÌNH có ghi số lượng. Dòng ở phần thông số / tiêu chí / chi tiết kỹ thuật KHÔNG phải phụ kiện.
- co_tem: true nếu là thiết bị thường có tem nhãn riêng (máy, bộ nguồn, bộ ghi, bàn máy, máy tính, màn hình, máy in, hoặc có ghi model/hãng); false với vật tư, cáp, bao, giấy, phụ kiện tích hợp.
  Dòng "Máy chính ..." / "Thân máy ..." / "Thiết bị chính ..." trong cấu hình chính là thiết bị chính (tem đã ở dòng máy chính) -> co_tem=false.
- Mỗi thiết bị chính chỉ là MỘT danh mục: nếu tài liệu nhắc lại cùng thiết bị ở nhiều bảng (bảng tổng hợp, bảng cấu hình, bảng thông số), gộp lại, không tạo danh mục trùng.
- ky_ma_hieu: ký mã hiệu / mã hàng / REF / Catalog No. / Part No. nếu tài liệu ghi rõ cho thiết bị đó (khác với model), không có thì để trống.
- so_chung_thu, don_vi_yeu_cau, ngay: chỉ điền nếu tài liệu có ghi, không suy đoán.
- Không bịa thông tin, trường không có thì để chuỗi rỗng.

NỘI DUNG TÀI LIỆU:
{document}"""

ACCESSORY_SCHEMA = {
    "type": "object",
    "properties": {
        "ten": {"type": "string"},
        "ghi_chu": {"type": "string"},
        "sl": {"type": "number"},
        "thuoc": {"type": "string"},
        "dong": {"type": "integer"},
        "don_vi": {"type": "string"},
        "model": {"type": "string"},
        "hang": {"type": "string"},
        "nuoc": {"type": "string"},
        "co_tem": {"type": "boolean"},
        "ky_ma_hieu": {"type": "string"},
    },
    "required": ["ten", "ghi_chu", "sl", "thuoc", "dong", "don_vi", "model", "hang", "nuoc", "co_tem", "ky_ma_hieu"],
}

SCHEMA = {
    "type": "object",
    "properties": {
        "so_chung_thu": {"type": "string"},
        "don_vi_yeu_cau": {"type": "string"},
        "ngay": {"type": "string"},
        "danh_muc": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "stt": {"type": "string"},
                    "ten_hang": {"type": "string"},
                    "mo_ta": {"type": "string"},
                    "model": {"type": "string"},
                    "ky_ma_hieu": {"type": "string"},
                    "nhan_hieu": {"type": "string"},
                    "hang_sx": {"type": "string"},
                    "nuoc_sx": {"type": "string"},
                    "chu_so_huu": {"type": "string"},
                    "so_luong": {"type": "number"},
                    "don_vi": {"type": "string"},
                    "phu_kien": {"type": "array", "items": ACCESSORY_SCHEMA},
                },
                "required": ["stt", "ten_hang", "mo_ta", "model", "ky_ma_hieu", "nhan_hieu", "hang_sx", "nuoc_sx", "chu_so_huu", "so_luong", "don_vi", "phu_kien"],
            },
        },
    },
    "required": ["so_chung_thu", "don_vi_yeu_cau", "ngay", "danh_muc"],
}


def _para_text(p) -> str:
    """Text of one paragraph; tabs become spaces and manual line breaks become " / "."""
    out = []
    for r in p.iter(qn("w:r")):
        for child in r:
            if child.tag == qn("w:t"):
                out.append(child.text or "")
            elif child.tag in (qn("w:tab"), qn("w:ptab")):
                out.append(" ")
            elif child.tag == qn("w:cr") or (child.tag == qn("w:br") and child.get(qn("w:type")) in (None, "textWrapping")):
                out.append("\n")
            elif child.tag == qn("w:noBreakHyphen"):
                out.append("-")
    parts = [re.sub(r" {2,}", " ", part).strip() for part in "".join(out).split("\n")]
    return unicodedata.normalize("NFC", " / ".join(part for part in parts if part))


def _cell_text(tc) -> str:
    return " / ".join(text for text in (_para_text(p) for p in tc.iter(qn("w:p"))) if text)


def doc_to_docx(data: bytes) -> bytes:
    """Convert a legacy Word .doc (or RTF saved as .doc) to .docx with headless LibreOffice."""
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        raise RuntimeError("LibreOffice is not installed")
    with tempfile.TemporaryDirectory(prefix="gskt-doc-") as tmp:
        src = Path(tmp) / "input.doc"
        src.write_bytes(data)
        subprocess.run(
            [soffice, f"-env:UserInstallation=file://{tmp}/profile", "--headless", "--norestore",
             "--convert-to", "docx:MS Word 2007 XML", "--outdir", tmp, str(src)],
            check=True, timeout=90, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        out = Path(tmp) / "input.docx"
        if not out.exists():
            raise RuntimeError("LibreOffice produced no output")
        return out.read_bytes()


SPEC_HEADING = re.compile(r"(?i)^\W*(?:[IVX]+|\d+)?[.)]?\s*(?:các\s+)?(?:tiêu chí|thông số|yêu cầu|chi tiết|đặc tính|chỉ tiêu)\s+(?:về\s+)?kỹ\s*thuật")
OTHER_HEADING = re.compile(r"(?i)^\W*(?:[IVX]+|\d+)?[.)]?\s*(?:yêu cầu|thông tin|cấu hình|điều kiện|tiêu chí)\s*(?:chung|khác|cung cấp|bảo hành)?\s*:?\s*$|^\W*(?:[IVX]+|\d+)?[.)]?\s*(?:yêu cầu\s+|phần\s+)?cấu hình|trong đó (?:đã )?bao gồm")
GROUP_HEADER = re.compile(r"(?i)\bmỗi\s+(?:[^\s,:;]+\s+){1,3}?(?:bao\s+gồm|gồm|có)\b")
SUB_NUMBER = re.compile(r"^\s*\d+(?:\.\d+)+\.?\s*$")
BULLET = re.compile(r"^\s*(?:[-–+•*]|(?:[a-zđ]|[ivx]{1,4})\))\s*|^\s*(?:[a-zđ]|[ivx]{1,4})\.\s+")
LIST_HEADER = re.compile(r"(?i)(?:\b(?:bao\s+gồm|gồm)|:)\s*$")
NUM_WORDS = {"một": 1, "hai": 2, "ba": 3, "bốn": 4, "năm": 5, "sáu": 6, "bảy": 7, "tám": 8, "chín": 9, "mười": 10}
UNITS = (r"(?:hệ\s+thống|cái|chiếc|bộ|hộp|ống|bình|viên|cuộn|tấm|lọ|túi|gói|sợi|dây|đôi|cặp|quyển|cuốn|tờ|thùng|kiện|máy|con|chai"
         r"|lít|mét|m|trạm|set|pcs|pc|cây|thanh|bao|khay|vỉ|tuýp|miếng|bản|tập|quả|ổ|license)")
_UNIT_END = r"(?![^\W\d_]|\s*/)"
_WORDS = "|".join(NUM_WORDS)
QTY = re.compile(rf"(?i)[:：]\s*(?:(?:{_WORDS})\s*)?\(?0*(\d+)(?![.,]?\d)\)?\s*(?:\([^)]*\)\s*)?({UNITS}){_UNIT_END}")
QTY_WORD = re.compile(rf"(?i)[:：]\s*({_WORDS})\s+({UNITS}){_UNIT_END}")
QTY_LOOSE = re.compile(rf"(?i)(?<![\w.,/])0*(\d+)(?![.,]?\d)\s*(?:\([^)]*\)\s*)?({UNITS}){_UNIT_END}")
NOT_QTY = re.compile(r"(?i)\b(?:model|ký mã hiệu|mã hiệu|ref|bảo hành|kích thước|công suất|điện áp|dung tích|trọng lượng|đường kính|chiều (?:dài|rộng|cao)|độ phân giải)\b")
CELL_QTY = re.compile(rf"(?i)\s*0*(\d+(?:[.,]\d+)?)\s*(?:\([^)]*\)\s*)?({UNITS})?\s*\.?\s*")
GROUP_QTY = re.compile(r"(?i)số lượng[^:：\d]{0,20}[:：]?\s*0*(\d+)\s*(?:\([^)]*\)\s*)?([^\W\d_]+(?:\s+thống)?)?")
HEADER_CELL = re.compile(r"(?i)^\W*(?:stt|tt|số\s*tt|số thứ tự|tên|danh mục|nội dung|mô tả|hàng hóa|chủng loại|model|ký mã hiệu|mã hiệu|ký hiệu"
                         r"|hãng|nhà sản xuất|nước|xuất xứ|đvt|đ\.v\.t|đơn vị|số lượng|sl|s\.l|khối lượng|ghi chú|yêu cầu|đáp ứng|e-?hs|hsmt|hsdt"
                         r"|tham chiếu|chào|thành tiền|đơn giá)(?![^\W\d_])")
PARA_NUMBER = re.compile(r"(?i)^(?:danh\s+mục|mục|stt)\s*(?:số\s*)?(\d+[a-z]?)\s*[:.\-–]\s*|^(\d{1,3}(?:\.\d{1,3})+)\.?\s+|^(\d{1,3})[.)]\s+")
LABEL = re.compile(r"(?i)(?<![^\s,;(/–-])(model|ký mã hiệu|mã hiệu|hãng|nhà sản xuất|cơ sở sản xuất|thương hiệu|xuất xứ|nước"
                   r"|nhãn hiệu|nhãn mác|tên thương mại|năm sản xuất|số lượng)(?![^\W\d_])([^:：;,()]{0,50}?)(?:\(([^)]{1,40})\))?\s*[:：]")


def _is_data_stt(text: str) -> bool:
    return bool(re.match(r"\s*\d", text or ""))


def _header_score(cells: list[str]) -> int:
    return sum(1 for c in cells if c and len(c) <= 60 and ":" not in c and HEADER_CELL.match(c))


def _row_cells(tr) -> tuple[list[str], list[str]]:
    """Cells laid out on the table grid: (data, labels). Horizontally merged cells keep their text in the first
    grid column only (labels repeat it across the span); vertically merged continuation cells are empty."""
    data: list[str] = []
    labels: list[str] = []
    trpr = tr.find(qn("w:trPr"))
    before = trpr.find(qn("w:gridBefore")) if trpr is not None else None
    if before is not None:
        skip = int(before.get(qn("w:val")) or 0)
        data += [""] * skip
        labels += [""] * skip
    for tc in tr.findall(qn("w:tc")):
        tcpr = tc.find(qn("w:tcPr"))
        span, cont = 1, False
        if tcpr is not None:
            gs = tcpr.find(qn("w:gridSpan"))
            span = max(1, int(gs.get(qn("w:val")) or 1)) if gs is not None else 1
            vm = tcpr.find(qn("w:vMerge"))
            cont = vm is not None and vm.get(qn("w:val")) in (None, "continue")
        text = "" if cont else _cell_text(tc)
        data += [text] + [""] * (span - 1)
        labels += [text] * span
    return data, labels


def _column_map(labels: list[str]) -> dict:
    labels = [re.sub(r"\s+", " ", h.lower()).strip() for h in labels]

    def find(pattern, full=False, exclude=None):
        for i, h in enumerate(labels):
            if (re.fullmatch(pattern, h) if full else re.search(pattern, h)) and not (exclude and re.search(exclude, h)):
                return i
        return None

    cols = {
        "n": len(labels),
        "offer": find(r"hsdt|đáp ứng|chào|cung cấp|thực tế", exclude=r"tham chiếu"),
        "qty": find(r"\W*(số lượng|sl|s\.l|khối lượng)(\s*\(.*\))?\W*", full=True),
        "unit": find(r"\W*(đvt|đơn vị( tính)?|đ\.v\.t)\W*", full=True),
        "name": find(r"tên|danh mục|nội dung|mô tả|hàng hóa"),
        "ref": {i for i, h in enumerate(labels) if "tham chiếu" in h},
    }
    cols["model"] = find(r"model|ký mã hiệu|mã hiệu|ký hiệu", exclude=r"tên|danh mục|nội dung|mô tả")
    cols["maker"] = find(r"hãng|nhà sản xuất", exclude=r"tên|danh mục|nội dung|mô tả|sở hữu")
    cols["country"] = find(r"nước|xuất xứ", exclude=r"tên|danh mục|nội dung|mô tả|sở hữu")
    if cols["offer"] is None and cols["qty"] is not None:
        cols["offer"] = cols["name"]
    request = any(re.search(r"yêu cầu|hsmt", h) for h in labels)
    text_cols = [i for i, h in enumerate(labels) if h and i and i not in (cols["qty"], cols["unit"]) and not re.search(r"ghi chú|stt", h)]
    cols["mixed"] = cols["offer"] is None and request and len(text_cols) >= 2
    return cols


def _numbering(doc) -> dict:
    """numId -> {ilvl: (numFmt, lvlText, left indent)}."""
    try:
        root = doc.part.numbering_part.element
    except Exception:
        return {}
    abstract = {}
    for an in root.findall(qn("w:abstractNum")):
        levels = {}
        for lvl in an.findall(qn("w:lvl")):
            fmt, text = lvl.find(qn("w:numFmt")), lvl.find(qn("w:lvlText"))
            levels[int(lvl.get(qn("w:ilvl")) or 0)] = (
                fmt.get(qn("w:val")) if fmt is not None else "decimal",
                text.get(qn("w:val")) if text is not None else "",
                _ppr_props(lvl.find(qn("w:pPr")))[2],
            )
        abstract[an.get(qn("w:abstractNumId"))] = levels
    nums = {}
    for num in root.findall(qn("w:num")):
        ref = num.find(qn("w:abstractNumId"))
        nums[num.get(qn("w:numId"))] = abstract.get(ref.get(qn("w:val")) if ref is not None else None, {})
    return nums


def _ppr_props(ppr) -> tuple:
    """(numId, ilvl, left indent) set directly on a pPr."""
    if ppr is None:
        return None, None, None
    num_id = ilvl = left = None
    numpr = ppr.find(qn("w:numPr"))
    if numpr is not None:
        n, lv = numpr.find(qn("w:numId")), numpr.find(qn("w:ilvl"))
        num_id = n.get(qn("w:val")) if n is not None else None
        ilvl = int(lv.get(qn("w:val")) or 0) if lv is not None else None
    ind = ppr.find(qn("w:ind"))
    if ind is not None:
        value = ind.get(qn("w:left")) or ind.get(qn("w:start"))
        left = int(value) if value and value.lstrip("-").isdigit() else None
    return num_id, ilvl, left


def _style_props(doc):
    styles = {s.get(qn("w:styleId")): s for s in doc.styles.element.findall(qn("w:style"))}

    def props(style_id, depth=0) -> tuple:
        style = styles.get(style_id)
        if style is None or depth > 8:
            return None, None, None
        base = style.find(qn("w:basedOn"))
        inherited = props(base.get(qn("w:val")), depth + 1) if base is not None else (None, None, None)
        own = _ppr_props(style.find(qn("w:pPr")))
        return tuple(o if o is not None else i for o, i in zip(own, inherited))
    return props


def _roman(n: int) -> str:
    out = ""
    for value, sym in ((10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")):
        while n >= value:
            out, n = out + sym, n - value
    return out


def _list_label(levels: dict, counters: list[int], ilvl: int) -> tuple[str, bool]:
    """Rendered auto-number ("1.", "1.2.", "a)") and whether it is a bullet."""
    fmt, text, _ = levels.get(ilvl, ("decimal", "", None))
    if fmt in ("bullet", "none"):
        return "-", True

    def render(m):
        k = int(m.group(1)) - 1
        n = counters[k] if 0 <= k < len(counters) else 1
        f = levels.get(k, ("decimal",))[0]
        if f == "lowerLetter":
            return chr(96 + (n - 1) % 26 + 1)
        if f == "upperLetter":
            return chr(64 + (n - 1) % 26 + 1)
        if f in ("lowerRoman", "upperRoman"):
            return _roman(n) if f == "lowerRoman" else _roman(n).upper()
        return f"{n:02d}" if f == "decimalZero" else str(n)
    label = re.sub(r"%(\d)", render, text or "%1.").strip()
    return label, fmt not in ("decimal", "decimalZero")


