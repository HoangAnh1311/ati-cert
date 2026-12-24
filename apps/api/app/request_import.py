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
from typing import Callable, Optional

import httpx
from docx import Document
from docx.oxml.ns import qn

from . import config, docgen, vision

log = logging.getLogger("gskt")

MAX_CELL_CHARS = 600
# configuration cells list every sub-component inline, so the offer column is never cut short
MAX_OFFER_CHARS = 4000
MAX_REFERENCE_CHARS = 80

PROMPT = """Bạn là giám định viên. Dưới đây là nội dung file Word yêu cầu giám định / bảng chào đáp ứng kỹ thuật của một công ty.
Mỗi công ty trình bày khác nhau. Hãy trích xuất thông tin cần cho CHỨNG THƯ GIÁM ĐỊNH.

Quy tắc:
- Nếu tài liệu có 2 cột "yêu cầu" (E-HSMT) và "chào/đáp ứng" (E-HSDT), LUÔN lấy giá trị ở cột chào/đáp ứng (hàng thực tế được cung cấp).
- Mỗi danh mục là một thiết bị chính có STT riêng (ví dụ STT 12, 41).
- KHÔNG lấy bảng giá phụ tùng / linh kiện thay thế / vật tư tiêu hao / phụ kiện mua thêm (hàng báo giá để mua sau, không phải thiết bị được giám định).
- ten_hang: tên thiết bị chính (dòng đầu). mo_ta: dòng mô tả trong ngoặc ngay sau tên (bỏ dấu ngoặc), ví dụ "Máy siêu âm kèm phụ kiện" hoặc "Tên thương mại: ...".
- so_luong: số lượng của danh mục (ví dụ "Số lượng: 03 cái" -> 3, "Số lượng: 02 Hệ thống" -> 2). don_vi: đơn vị tính đó (cái, máy, Hệ thống...).
- phu_kien: lấy ĐẦY ĐỦ, THEO ĐÚNG THỨ TỰ mọi mục trong phần CẤU HÌNH / "trong đó đã bao gồm", kể cả dòng "Máy chính ..." và các dòng có thông số trong tên.
  KHÔNG lấy thông số kỹ thuật, yêu cầu chung, bảo hành.
- ten: giữ nguyên tên kèm thông số (ví dụ "Đầu dò convex 3.5MHz", "Máy chính màn hình 21.5 inch"), chỉ bỏ phần số lượng ": 01 cái" và cụm trong ngoặc.
  KHÔNG chép "Model: …", "REF: …", "Lot: …", "Hãng: …" vào ten (các thông tin đó điền vào trường riêng).
- model / hang / nuoc của một phụ kiện: chỉ lấy khi ghi cho chính phụ kiện đó, không lấy của thiết bị chính hay của mục khác.
- ghi_chu: cụm trong ngoặc như "Tích hợp theo máy chính", "Đi kèm theo máy chính", "Mua ngoài tại Việt Nam" (bỏ dấu ngoặc, để trống nếu không có).
- Mỗi dòng tài liệu có mã [Lnn]. dong: số nn của dòng chứa mục đó trong phần CẤU HÌNH (không phải dòng ở phần thông số kỹ thuật).
- sl: con số ghi ngay sau tên mục đó ("Đầu đo: 02 cái" -> 2). KHÔNG tự nhân các cấp.
- thuoc: nếu mục nằm trong một mục "..., mỗi máy bao gồm:" / "mỗi bộ gồm:", ghi nguyên văn tên mục cha đó; không thì để trống.
- CHỈ lấy các mục trong phần CẤU HÌNH có ghi số lượng. Dòng ở phần thông số / tiêu chí / chi tiết kỹ thuật KHÔNG phải phụ kiện.
- Thành phần có thể có thành phần con: các dòng gạch đầu dòng (-, +, •, a)…) liệt kê ngay dưới một mục cấu hình là thành phần con của mục đó,
  lấy cả khi không ghi số lượng (sl=1). Giữ đúng thứ tự cha trước, con ngay sau. Dòng "Model:", "Hãng:", "Nước sản xuất:"… dưới một mục là thông tin của mục đó, không phải thành phần.
  Ngoại lệ: các dòng "+ …" viết liền trong cùng ô với mục cha thì bỏ qua (hệ thống tự đọc), chỉ ghi mục cha.
- co_tem: true nếu là thiết bị thường có tem nhãn riêng (máy, bộ nguồn, bộ ghi, bàn máy, máy tính, màn hình, máy in, hoặc có ghi model/hãng); false với vật tư, cáp, bao, giấy, phụ kiện tích hợp.
  Dòng "Máy chính ..." / "Thân máy ..." / "Thiết bị chính ..." trong cấu hình chính là thiết bị chính (tem đã ở dòng máy chính) -> co_tem=false.
- Mỗi thiết bị chính chỉ là MỘT danh mục: nếu tài liệu nhắc lại cùng thiết bị ở nhiều bảng (bảng tổng hợp, bảng cấu hình, bảng thông số), gộp lại, không tạo danh mục trùng.
  Nhưng các danh mục có STT riêng, mỗi danh mục có số lượng và cấu hình riêng thì GIỮ RIÊNG, kể cả khi cùng tên và cùng model.
- ky_ma_hieu: ký mã hiệu / mã hàng / REF / Catalog No. / Part No. nếu tài liệu ghi rõ cho thiết bị đó (khác với model), không có thì để trống.
- so_chung_thu, don_vi_yeu_cau, ngay: chỉ điền nếu tài liệu có ghi, không suy đoán. don_vi_yeu_cau là tên một công ty / đơn vị
  (không phải tên gói thầu, dự án hay hàng hóa). ngay phải đủ ngày/tháng/năm; ngày bỏ trống (ví dụ "ngày   tháng 11 năm 2026") thì để rỗng.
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
    if not soffice and shutil.which("textutil"):
        with tempfile.TemporaryDirectory(prefix="gskt-doc-") as tmp:
            src, out = Path(tmp) / "input.doc", Path(tmp) / "input.docx"
            src.write_bytes(data)
            subprocess.run(["textutil", "-convert", "docx", "-output", str(out), str(src)],
                           check=True, timeout=90, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return out.read_bytes()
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
# a heading that opens a list of replacement parts / consumables / optional extras: priced for later, not delivered now
SPARE_HEADING = re.compile(r"(?i)^\W*(?:phụ\s+lục\b[^:]{0,12}:?\s*|(?:[IVX]+|\d+|[A-Z])[.)]\s*)?(?:bảng\s+(?:báo\s+)?giá\s+|danh\s+(?:mục|sách)\s+|bảng\s+kê\s+)?(?:các\s+)?"
                           r"(?:phụ\s+tùng|linh\s+kiện|vật\s+tư|phụ\s+kiện)[^.;]{0,30}?(?:thay\s+thế|tiêu\s+hao|mua\s+thêm|tùy\s+chọn|lựa\s+chọn)")
APPENDIX_HEADING = re.compile(r"(?i)^\W*phụ\s+lục\b")
CONFIG_INTRO = re.compile(r"(?i)(?:kèm|cùng)\s+(?:theo\s+)?(?:thiết bị phụ trợ|phụ kiện)[^/]{0,60}trong\s+đó\s+(?:đã\s+)?bao\s+gồm|/\s*trong\s+đó\s+(?:đã\s+)?bao\s+gồm\s*:?\s*$")
GROUP_HEADER = re.compile(r"(?i)\bmỗi\s+(?:[^\s,:;]+\s+){1,3}?(?:bao\s+gồm|gồm|có)\b")
SUB_NUMBER = re.compile(r"^\s*\d+(?:\.\d+)+\.?\s*$")
BULLET = re.compile(r"^\s*(?:[-–+•*]|(?:[a-zđ]|[ivx]{1,4})\))\s*|^\s*(?:[a-zđ]|[ivx]{1,4})\.\s+")
# an item that announces its parts: "Computer with a capture card…", "Main unit includes…"
SET_HEAD = re.compile(r"(?i)(?<![^\W\d_])(?:kèm|gồm)(?![^\W\d_])")
LIST_HEADER = re.compile(r"(?i)(?:\b(?:bao\s+gồm|gồm)|:)\s*$")
# a segment that only describes the item before it ("Lot number: 3168", "Expiry date: …", "Product code: …"), never a component
_ATTR = (r"(?:số\s*lot|lot|hạn\s*(?:sử\s*)?dụng|hsd|ký\s*mã\s*hiệu|mã\s*hiệu|model|mã\s*ref|ref|hãng|nhà\s*sản\s*xuất|xuất\s*xứ"
         r"|nước(?:\s*sản\s*xuất)?|năm\s*sản\s*xuất|nhãn\s*hiệu|số\s*s/?n|s\s*/\s*n|serial(?:\s*(?:number|no\.?))?|số\s*seri(?:al)?|cat\.?\s*no|lot\s*no|ref\s*no|chủ\s*sở\s*hữu|số\s*lượng)(?![^\W\d_])[^:：]{0,40}[:：]")
ATTR_SEG = re.compile(rf"(?i)^\s*{_ATTR}")
ATTR_SPLIT = re.compile(rf"(?i)\s*/\s*(?={_ATTR})")
INLINE_QTY = re.compile(r"(?i)(?:số\s*lượng\s*)?[:：]\s*0*(\d+(?:[.,]\d+)?)\s*([^\W\d_]{1,8})\b")
NUM_WORDS = {"một": 1, "hai": 2, "ba": 3, "bốn": 4, "năm": 5, "sáu": 6, "bảy": 7, "tám": 8, "chín": 9, "mười": 10}
UNITS = (r"(?:hệ\s+thống|cái|chiếc|bộ|hộp|ống|bình|viên|cuộn|tấm|lọ|túi|gói|sợi|dây|đôi|cặp|quyển|cuốn|tờ|thùng|kiện|máy|con|chai"
         r"|lít|mét|m|trạm|set|pcs|pc|cây|thanh|bao|khay|vỉ|tuýp|miếng|bản|tập|quả|ổ|license)")
_UNIT_END = r"(?!\w|\s*/)"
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
        "offer": find(r"hsdt|đáp ứng|chào|cung cấp|thực tế|cấu hình|đặc tính", exclude=r"tham chiếu|thông số"),
        "qty": find(r"\W*(số lượng|sl|s\.l|khối lượng)(\s*\(.*\))?\W*", full=True),
        "unit": find(r"\W*(đvt|đơn vị( tính)?|đ\.v\.t)\W*", full=True),
        "name": find(r"tên|danh mục|nội dung|mô tả|hàng hóa"),
        "ref": {i for i, h in enumerate(labels) if "tham chiếu" in h},
    }
    cols["model"] = find(r"model|ký mã hiệu|mã hiệu|ký hiệu", exclude=r"tên|danh mục|nội dung|mô tả")
    cols["maker"] = find(r"hãng|nhà sản xuất", exclude=r"tên|danh mục|nội dung|mô tả|sở hữu")
    cols["country"] = find(r"nước|xuất xứ", exclude=r"tên|danh mục|nội dung|mô tả|sở hữu")
    cols["sn"] = find(r"seri|serial|s\s*/\s*n\b", exclude=r"tên|danh mục|nội dung|mô tả")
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


def docx_lines(data: bytes) -> list[dict]:
    """Document as numbered lines; for tables, which cell is the offered (E-HSDT) value and whether the row sits in a spec section."""
    doc = Document(BytesIO(data))
    lines: list[dict] = []
    in_spec = False
    in_aside = False
    numbering = _numbering(doc)
    style_props = _style_props(doc)
    counters: dict[str, list[int]] = {}

    def add(cells: list[str], offer: str, stt: str, rendered: str, qty=None, **extra) -> None:
        nonlocal in_spec, in_aside
        for cell in cells:
            if len(cell) <= 120 and SPARE_HEADING.search(cell):
                in_aside, in_spec = True, False
                break
            if len(cell) <= 120 and APPENDIX_HEADING.search(cell):
                in_aside = False
            if len(cell) <= 80 and SPEC_HEADING.search(cell):
                in_spec, in_aside = True, False
                break
            if len(cell) <= 80 and OTHER_HEADING.search(cell):
                in_spec = in_aside = False
                break
        lines.append({"id": len(lines) + 1, "offer": offer, "stt": stt, "spec": in_spec, "aside": in_aside, "text": rendered, "qty": qty,
                      "kind": "p", "qtys": [], "cols": {}, "mixed": False, "depth": None, **extra})

    def paragraph(block) -> None:
        text = _para_text(block)
        if not text:
            return
        ppr = block.find(qn("w:pPr"))
        style = ppr.find(qn("w:pStyle")) if ppr is not None else None
        own = _ppr_props(ppr)
        inherited = style_props(style.get(qn("w:val"))) if style is not None else (None, None, None)
        num_id = own[0] if own[0] is not None else inherited[0]
        levels = numbering.get(num_id) if num_id not in (None, "0") else None
        if levels is not None:
            ilvl = min(8, own[1] if own[1] is not None else (inherited[1] or 0))
            count = counters.setdefault(num_id, [0] * 9)
            count[ilvl] += 1
            count[ilvl + 1:] = [0] * (8 - ilvl)
            label, bullet = _list_label(levels, count, ilvl)
            left = own[2] if own[2] is not None else levels.get(ilvl, (None, None, None))[2]
            left = left if left is not None else (inherited[2] or 0) + 360 * ilvl
            if bullet:
                add([text], "- " + text, "", f"{label} {text}", indent=left)
            else:
                add([text], text, label, f"{label} {text}", indent=left)
            return
        m = PARA_NUMBER.match(text)
        if m:
            add([text], text[m.end():], next(g for g in m.groups() if g), text)
        else:
            add([text], text, "", text)

    last_cols = None
    for block in doc.element.body.iterchildren():
        if block.tag == qn("w:p"):
            paragraph(block)
        elif block.tag == qn("w:tbl"):
            rows = [_row_cells(tr) for tr in block.iter(qn("w:tr"))]
            rows = [r for r in rows if any(r[0])]
            header_rows: set[int] = set()
            cols = None
            for i, (cells, labels) in enumerate(rows[:3]):
                if _header_score(labels) >= 2 and not _is_data_stt(labels[0]):
                    header_rows.add(i)
                    for j in range(i + 1, min(i + 3, len(rows))):
                        sub = rows[j][1]
                        if _header_score(sub) < 1 or _is_data_stt(sub[0]) or any(len(c) > 60 for c in sub):
                            break
                        header_rows.add(j)
                    merged = [" ".join(rows[j][1][k] if k < len(rows[j][1]) else "" for j in sorted(header_rows))
                              for k in range(max(len(rows[j][1]) for j in header_rows))]
                    cols = _column_map(merged)
                    break
            if cols is None and last_cols is not None and rows and len(rows[0][0]) == last_cols["n"]:
                cols = last_cols
            last_cols = cols or last_cols
            for i, (cells, labels) in enumerate(rows):
                rendered = "| " + " | ".join(c if len(c) <= MAX_CELL_CHARS else c[:MAX_CELL_CHARS] + "…" for c in cells) + " |"
                if i in header_rows or (i > max(header_rows, default=-1) and _header_score(labels) >= 2 and not _is_data_stt(labels[0])):
                    # In E-HSDT tables the numbered section dividers also look like
                    # column headers. Only dividers should change the current section.
                    divider = re.fullmatch(r"[IVX]+[.)]?", cells[0].strip(), re.I)
                    add(cells[1:] if divider else [], "", "", rendered, kind="header")
                    continue
                c = cols or {"offer": None, "qty": None, "unit": None, "ref": set(), "model": None, "maker": None, "country": None, "mixed": False}
                get = lambda k: cells[c[k]] if c.get(k) is not None and c[k] < len(cells) else ""
                limited = []
                # without an offer column every cell may be the one listing the configuration
                offer_cells = {c["offer"]} if c.get("offer") is not None else set() if in_spec else set(range(len(cells)))
                for k, cell in enumerate(cells):
                    limit = MAX_REFERENCE_CHARS if k in c["ref"] else MAX_OFFER_CHARS if k in offer_cells else MAX_CELL_CHARS
                    limited.append(cell if len(cell) <= limit else cell[:limit] + "…")
                stt = cells[0] if len(cells) >= 3 and len(cells[0]) <= 8 else ""
                offer = get("offer")
                if not offer.strip() or c["mixed"]:
                    used = {c.get("qty"), c.get("unit"), c.get("sn")}
                    offer = " / ".join(cell for k, cell in enumerate(cells)
                                       if cell and not (k == 0 and stt) and k not in used and k not in c["ref"])
                qtys = []
                unit = get("unit").strip().lower()
                for seg in _segments(get("qty")):
                    m = CELL_QTY.fullmatch(seg)
                    if not m:
                        qtys = []
                        break
                    qtys.append((float(m.group(1).replace(",", ".")), re.sub(r"\s+", " ", (m.group(2) or unit or "cái").lower())))
                fields = {k: get(k).strip() for k in ("model", "maker", "country", "sn") if c.get(k) is not None and c[k] != c.get("offer")}
                if fields and c.get("maker") is not None and c["maker"] == c.get("country"):
                    fields["joint"] = "1"
                add(cells, offer, stt, "| " + " | ".join(limited) + " |", qtys[0] if len(qtys) == 1 else None,
                    kind="row", qtys=qtys, cols=fields, mixed=c["mixed"], unit=unit)
    indents = sorted({line["indent"] for line in lines if line.get("indent") is not None})
    for line in lines:
        if line.get("indent") is not None:
            line["depth"] = indents.index(line.pop("indent")) + 1
    return lines


def docx_to_text(data: bytes) -> str:
    return "\n".join(f"[L{line['id']}] {line['text']}" for line in docx_lines(data))


def _title(text: str) -> str:
    """ALL-CAPS names in Vietnamese sentence case; codes with digits keep their case."""
    text = (text or "").strip()
    letters = [c for c in text if c.isalpha()]
    if letters and all(c.isupper() for c in letters):
        text = " ".join(w if re.search(r"\d", w) else w.lower() for w in text.split(" "))
        return text[:1].upper() + text[1:]
    return text


def _unit(text) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def to_item(group: dict) -> dict:
    """Map one extracted group onto the catalog item shape used by the certificate."""
    phu_kien = []
    for i, acc in enumerate(group.get("phu_kien", []), start=1):
        entry = {
            "key": f"a{i}",
            "ten": acc.get("ten", "").strip(),
            "ghi_chu": acc.get("ghi_chu", ""),
            "sl_moi_may": acc.get("sl_moi_may", 1),
            "don_vi": _unit(acc.get("don_vi")) or "cái",
            "co_tem": bool(acc.get("co_tem")),
            "cong_thuc": acc.get("cong_thuc", ""),
            "ky_ma_hieu": (acc.get("ky_ma_hieu") or "").strip(),
            "ref": (acc.get("ref") or "").strip(),
            "lot": (acc.get("lot") or "").strip(),
            "sn_doc": list(acc.get("sn_doc") or []),
            "tem_src": "ai",
        }
        if acc.get("dong_them"):
            entry["dong_them"] = [d for d in acc["dong_them"] if (d or "").strip()]
        doc = {k: (acc.get(k) or "").strip() for k in ("model", "hang", "nuoc")}
        if entry["co_tem"]:
            entry.update(doc)
            entry.update({"truong": ["model", "sn", "year", "maker", "country"], "nhan_dien": ""})
        elif any(doc.values()):
            entry["_doc"] = doc
        phu_kien.append(entry)
    return {
        "key": group.get("model") or group.get("ten_hang", ""),
        "ten_hang": _title(group.get("ten_hang", "")),
        "mo_ta": group.get("mo_ta", "").strip().strip("()"),
        "model": group.get("model", ""),
        "ky_ma_hieu": (group.get("ky_ma_hieu") or "").strip(),
        "ref": (group.get("ref") or "").strip(),
        "lot": (group.get("lot") or "").strip(),
        "sn_doc": list(group.get("sn_doc") or []),
        "nhan_hieu": group.get("nhan_hieu", ""),
        "hang_sx": group.get("hang_sx", ""),
        "chu_so_huu": group.get("chu_so_huu", ""),
        "nuoc_sx": group.get("nuoc_sx", ""),
        "don_vi": _unit(group.get("don_vi")) or "cái",
        "nhan_dien": "",
        "phu_kien": phu_kien,
    }


def _ident(group: dict) -> str:
    return _norm_key(group.get("model")) or _norm_key(group.get("ten_hang"))


def _norm_key(text) -> str:
    return re.sub(r"[^0-9a-zà-ỹđ]", "", unicodedata.normalize("NFC", text or "").lower())


def is_main_body(acc: dict, group: dict) -> bool:
    name = (acc.get("ten") or "").strip().lstrip("-+ ").lower()
    if vision.MAIN_BODY.match(name):
        return True
    key = _norm_key(name)
    return bool(key) and key in (_norm_key(group.get("ten_hang")), _norm_key(group.get("model")))


def _fmt(qty) -> str:
    return str(int(qty)) if float(qty).is_integer() else str(qty)


def _tokens(text: str) -> set[str]:
    text = re.sub(r"\([^)]*\)", " ", unicodedata.normalize("NFC", text or "").lower())
    return {t for t in re.findall(r"[0-9a-zà-ỹđ.]+", text) if len(t) > 1 or t.isdigit()}


def _segments(offer: str) -> list[str]:
    return [seg.strip() for seg in re.split(r"\s+/\s+|;\s*", offer or "") if seg.strip()]


def _norm_stt(stt) -> str:
    """Row number as printed in the certificate: "013" -> "13", "a)" -> "a"; "" for anything that is not a row number."""
    stt = (stt or "").strip().rstrip(".)").strip()
    if re.fullmatch(r"\d+[A-Za-z]?(?:\.\d+[A-Za-z]?)*", stt):
        return re.sub(r"(?<!\d)0+(?=\d)", "", stt)
    return stt.lower() if re.fullmatch(r"[a-zA-Z]", stt) else ""


QTY_ONLY = re.compile(rf"(?i)^\s*(?:sl|số lượng)?\s*[:：]?\s*0*\d+(?:[.,]\d+)?\s*(?:\([^)]*\)\s*)?(?:{UNITS})?\s*$")


def _positions(lines: list[dict]) -> list[dict]:
    """Every cell segment in document order: the unit the nesting rules work on."""
    out = []
    for line in lines:
        for i, seg in enumerate(_segments(line["offer"])):
            out.append({"line": line, "seg": seg, "idx": i, "pos": len(out)})
    return out


def _head(seg: str) -> set[str]:
    return _tokens(re.split(r"[:：]", BULLET.sub("", seg), 1)[0])


def _locate(acc: dict, positions: list[dict], region: Optional[set] = None, config_only: bool = False,
            taken: Optional[set] = None) -> Optional[dict]:
    """Find the cell segment an extracted item came from; segments inside the item's own group region score higher and
    segments an earlier item already came from score lower (three rows with the same name are three different rows)."""
    name = _tokens(BULLET.sub("", acc.get("ten") or ""))
    if not name:
        return None
    best, best_score = None, 0.0
    hint = acc.get("dong")
    key = _norm_key(BULLET.sub("", acc.get("ten") or ""))
    for p in positions:
        if config_only and p["line"]["spec"]:
            continue
        head = _head(p["seg"])
        overlap = len(name & head) / len(name)
        ordered = key in _norm_key(p["seg"])
        if overlap < 0.6:
            if not (ordered and len(key) >= 4):
                continue
            overlap = 0.6
        score = (overlap + 0.2 * len(name & head) / max(1, len(head)) + (0.3 if ordered else 0) + (0.3 if not p["line"]["spec"] else 0)
                 + (0.2 if p["line"]["id"] == hint else 0) + (0.1 if _qty_at(positions, p) else 0) + (0.4 if region and p["pos"] in region else 0)
                 - (1 if taken and p["pos"] in taken else 0))
        if score > best_score:
            best, best_score = p, score
    return best


def _read_qty(seg: str) -> Optional[tuple[float, str]]:
    """First quantity with a known unit, skipping numbers that belong to a model, warranty or measurement."""
    for pattern in (QTY, QTY_WORD, QTY_LOOSE):
        for m in pattern.finditer(seg):
            clause = re.split(r"[,;]", seg[:m.start()])[-1]
            if NOT_QTY.search(clause):
                continue
            num = m.group(1).lower()
            return float(NUM_WORDS.get(num) or num), _unit(m.group(2))
    return None


def _at_head(name: str, seg: str) -> bool:
    tokens = _tokens(BULLET.sub("", name or ""))
    return not tokens or len(tokens & _head(seg)) >= 0.6 * len(tokens)


def _qty_at(positions: list[dict], p: dict, name: str = "") -> Optional[tuple[float, str]]:
    """Quantity written with the item, or in the next cell when the table has a separate quantity column."""
    line = p["line"]
    if line.get("mixed"):
        return None
    if line.get("qty") and p["idx"] == 0 and _at_head(name, p["seg"]):
        return line["qty"]
    seg = p["seg"]
    key = BULLET.sub("", name or "").strip().lower()
    at = seg.lower().find(key) if key else -1
    qty = _read_qty(seg[at:] if at > 0 else seg)
    if qty:
        return qty
    nxt = positions[p["pos"] + 1] if p["pos"] + 1 < len(positions) else None
    if nxt and nxt["line"] is line and QTY_ONLY.match(nxt["seg"]):
        bare = re.sub(r"(?i)^\s*(?:sl|số lượng)?\s*[:：]?\s*", "", nxt["seg"])
        return _read_qty(": " + bare) or _read_qty(": " + bare + " cái")
    return None


def _depth(stt: str) -> int:
    stt = (stt or "").strip().rstrip(".")
    return len(stt.split(".")) if re.fullmatch(r"\d+[A-Za-z]?(?:\.\d+[A-Za-z]?)*", stt) else 0


def _bullet_kind(mark: str) -> str:
    """"– " and "- " are one kind of marker, "a)" and "b." another, "ii)" another…"""
    mark = mark.strip().lower()
    if mark[:1] in "-–":
        return "-"
    if mark[:1] in "•*":
        return "•"
    if re.fullmatch(r"[ivx]{2,4}[.)]", mark):
        return "i"
    return mark[:1] if mark[:1] == "+" else "a"


def _is_attr(seg: str) -> bool:
    """A segment describing the item before it: a labelled field, or a bare continuation like "2646" / "01/07/2027 (lot 2646)"."""
    seg = BULLET.sub("", seg)
    # Allow short item names: "CPU" is a name, "2646" or "01/07/2027 (lot 2646)" is not
    return bool(ATTR_SEG.match(seg)) or not re.search(r"[^\W\d_]{3,}|[^\W\d_]{2}\s+[^\W\d_]{2}", re.sub(r"\([^)]*\)", "", seg))


def _inline_part(positions: list[dict], p: dict, first: Optional[int]) -> bool:
    """"Computer | Set | 01" written as "Computer / Case / Product code: … / Monitor / Model: …": a later segment of a row whose
    count sits in its own column is a part of that row's item when it has its own count or its own model/maker. The same
    holds when the row's first item announces a set with its count inline ("Computer with a card …: 01 set / Computer case
    / + Model: … / Monitor 22 inch: 01 unit")."""
    if first is None:
        return False
    head = positions[first]["seg"]
    if not (SET_HEAD.search(head) if _read_qty(head) else p["line"].get("qty")):
        return False
    seg = p["seg"]
    if len(seg) > 80 or LIST_HEADER.search(seg) or OTHER_HEADING.search(seg):
        return False
    nxt = positions[p["pos"] + 1] if p["pos"] + 1 < len(positions) else None
    described = nxt is not None and nxt["line"] is p["line"] and bool(re.match(r"(?i)\s*(?:model|ký\s*mã\s*hiệu|mã\s*hiệu|hãng)", BULLET.sub("", nxt["seg"])))
    return bool(INLINE_QTY.search(seg)) or described


def _spec_detail(positions: list[dict], p: dict) -> bool:
    """"Computer case Dell / … / Detailed configuration: / CPU … / Ram 8GB … / Monitor 22 inch: 01 unit": inside a cell whose
    parts carry their own counts, the bare lines under an in-cell heading describe the part above, they are not parts."""
    line = p["line"]
    if p["idx"] == 0 or BULLET.match(p["seg"]) or _is_attr(p["seg"]) or INLINE_QTY.search(p["seg"]) or LIST_HEADER.search(p["seg"]):
        return False
    nxt = positions[p["pos"] + 1] if p["pos"] + 1 < len(positions) else None
    if nxt is not None and nxt["line"] is line and ATTR_SEG.match(BULLET.sub("", nxt["seg"])):
        return False
    same = [q for q in positions if q["line"] is line]
    before = [q for q in same if 0 < q["idx"] < p["idx"]]
    heading = next((q for q in reversed(before) if LIST_HEADER.search(q["seg"]) and not re.search(r"\d", q["seg"])), None)
    if heading is None or any(INLINE_QTY.search(q["seg"]) for q in before if q["idx"] > heading["idx"]):
        return False
    return any(INLINE_QTY.search(q["seg"]) and not BULLET.match(q["seg"]) for q in same if q["idx"] > p["idx"])


def _list_heading(positions: list[dict], p: dict) -> bool:
    """"- Detailed configuration:": a bulleted line that only announces a list, not an item with its own count."""
    return (bool(LIST_HEADER.search(p["seg"]) or p["seg"].rstrip().endswith((":", "："))) and not re.search(r"\d", p["seg"])
            and not _qty_at(positions, p))


def _next_bullet(positions: list[dict], pos: int, kind: str) -> Optional[str]:
    """Marker kind of the first item after the run of `kind` items starting at pos (None at a plain segment or the end)."""
    for q in positions[pos + 1:]:
        seg = q["seg"]
        if seg.startswith("(") or _is_attr(seg):
            continue
        mark = BULLET.match(seg)
        if not mark or q["line"]["spec"]:
            return None
        if _bullet_kind(mark.group(0)) != kind:
            return _bullet_kind(mark.group(0))
    return None


def _group_children(positions: list[dict]) -> dict[int, int]:
    """Map segment position -> parent position from the document outline.

    A row numbered 7.1 (or a list paragraph indented deeper) belongs to the nearest row above it with a shorter
    number or an unnumbered row; a bulleted segment (- + • a) i.) belongs to the nearest non-bulleted segment above it.
    Spec sections and configuration headings end the outline."""
    parent_of: dict[int, int] = {}
    stack: list[tuple[int, int]] = []
    last_plain: Optional[int] = None
    line_first: dict[int, int] = {}
    # bullets under one plain segment: each new marker ("-" then "+") opens a level, a marker seen before closes back to it
    bullets: list[tuple[str, int]] = []
    for p in positions:
        line = p["line"]
        seg = p["seg"]
        if line["spec"] or (p["idx"] == 0 and len(seg) <= 80 and OTHER_HEADING.search(seg)):
            stack, last_plain, bullets = [], None, []
            continue
        if seg.startswith("(") or _is_attr(seg):
            continue
        mark = BULLET.match(seg)
        if mark:
            kind = _bullet_kind(mark.group(0))
            if (bullets and bullets[-1][0] != kind and not LIST_HEADER.search(seg)
                    and (kind not in (k for k, _ in bullets) or _list_heading(positions, positions[next(q for k, q in bullets if k == kind)]))
                    and _next_bullet(positions, p["pos"], kind) == bullets[-1][0]):
                # "- Detailed configuration:" / "• A" / "- a1" / "• B": a run of "-" between "•" items of the list a bare
                # "-" heading opened is nested in the "•" item above it, not a second list
                parent_of[p["pos"]] = bullets[-1][1]
                bullets.append((kind, p["pos"]))
                continue
            while bullets and bullets[-1][0] != kind and kind in (k for k, _ in bullets):
                bullets.pop()
            if bullets and bullets[-1][0] == kind:
                bullets.pop()
            elif bullets and not LIST_HEADER.search(positions[bullets[-1][1]]["seg"]) and not (kind == "+" and bullets[-1][0] == "-"):
                # a new marker only opens a level under an item that announces a list ("…, includes:"), or "+" under "-"
                bullets.pop()
            parent = bullets[-1][1] if bullets else last_plain
            if parent is not None:
                parent_of[p["pos"]] = parent
            bullets.append((kind, p["pos"]))
            continue
        bullets = []
        if p["idx"] == 0:
            depth = line.get("depth") or _depth(line["stt"])
            while stack and stack[-1][0] >= depth:
                stack.pop()
            if depth and stack:
                parent_of[p["pos"]] = stack[-1][1]
            stack.append((depth, p["pos"]))
            line_first[line["id"]] = p["pos"]
        elif _inline_part(positions, p, line_first.get(line["id"])):
            parent_of[p["pos"]] = line_first[line["id"]]
        elif line_first.get(line["id"]) in parent_of:
            parent_of[p["pos"]] = parent_of[line_first[line["id"]]]
        last_plain = p["pos"]
    return parent_of


def _label_kind(label: str) -> str:
    label = label.lower()
    if "sở hữu" in label or label.startswith(("nhãn", "tên", "năm", "số lượng")):
        return ""
    if re.search(r"model|ký mã hiệu|mã hiệu", label):
        return "model"
    if re.match(r"xuất xứ|nước", label):
        return "nuoc"
    if re.match(r"hãng|nhà|thương", label) and re.search(r"nước|xuất xứ", label):
        return "both"
    return "hang"


def _split_country(value: str) -> tuple[str, str]:
    """"Mizuho, Japan" -> ("Mizuho", "Japan")."""
    m = re.match(r"^(.*?)\s*[/,;]\s*([^/,;]+)$", value)
    if m and m.group(1) and docgen._is_country(m.group(2)):
        return m.group(1).strip(), m.group(2).strip()
    if docgen._is_country(value):
        return "", value
    return value, ""


CODE_LABEL = re.compile(r"(?i)(?<![^\s,;(/–-])(mã\s*ref|ref(?:\s*no\.?)?|cat\.?\s*no\.?|số\s*lot|lot(?:\s*no\.?)?|số\s*s\s*/\s*n|s\s*/\s*n"
                        r"|serial(?:\s*(?:no\.?|number))?|số\s*seri(?:al)?(?:\s*(?:number|no\.?))?)(?:\s+(?:máy|bộ|thiết\s*bị)(?:\s+chính)?)?\s*[:：]\s*")


CODE_ROW = re.compile(r"(?i)^\s*(?:số\s*)?(?:serial|seri|s\s*/\s*n|sn|lot|ref|mã\s*ref)\b(?!\s*[a-zà-ỹ]{4,}\s+[a-zà-ỹ]{4,})")

# a code value ends at the next "Label:" (", SL: 01 unit", ". Quantity: 02"), a dash aside or a sentence break
CODE_END = re.compile(r"\s+/\s+|\s*/\s*(?=[^/:：]{1,40}[:：])|\n|\s+[–—]\s+|[,.;]?\s+(?=[^\W\d_][^:：,;/\d]{0,25}[:：])|\.\s+(?=[^\W\d_])")


def _unbracket(value: str) -> str:
    """A value written inside brackets ends at the bracket that closes them: "(REF: BEN-1700)" -> "BEN-1700"."""
    depth = 0
    for i, ch in enumerate(value):
        depth += (ch == "(") - (ch == ")")
        if depth < 0:
            return value[:i]
    return value


def _codes(text: str) -> dict:
    """REF / LOT / serial numbers written in the request ("Reference: A71456", "Lot number: 2643; 2646", "Serial number: A1; A2")."""
    out: dict = {}
    matches = list(CODE_LABEL.finditer(text or ""))
    for i, m in enumerate(matches):
        label = re.sub(r"\s+", "", m.group(1).lower())
        kind = "lot" if "lot" in label else "ref" if "ref" in label or label.startswith("cat") else "sn"
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        value = _unbracket(CODE_END.split(text[m.end():end], 1)[0]).strip(" ,.;")
        if not value or kind in out:
            continue
        out[kind] = sn_list(value) if kind == "sn" else re.sub(r"\s*;\s*", "; ", value)
    return out


def sn_list(text: str) -> list[str]:
    return [s for s in (t.strip(" .") for t in re.split(r"[;,\n]|\s+/\s+|\s{2,}", text or "")) if re.search(r"\d", s) and len(s) >= 3]


def _consumable(text: str) -> bool:
    """Reagents, controls and other consumables carry a LOT or an expiry date instead of a serial number."""
    return bool(re.search(r"(?i)(?<![^\W\d_])(?:số\s*)?lot(?![^\W\d_])|hạn\s*(?:sử\s*)?dụng|(?<![^\W\d_])hsd(?![^\W\d_])", text))


def _labels(text: str) -> list[tuple[str, str, str]]:
    """Explicitly labelled "Model:", "Manufacturer:", "Origin:" values in the source text as (kind, value, qualifier),
    where qualifier is the component named in the label ("Model (recorder): ...")."""
    out = []
    matches = list(LABEL.finditer(text or ""))
    codes = [c.start() for c in CODE_LABEL.finditer(text or "")]
    for i, m in enumerate(matches):
        kind = _label_kind(m.group(1) + m.group(2))
        if not kind:
            continue
        end = min([matches[i + 1].start() if i + 1 < len(matches) else len(text)] + [c for c in codes if c >= m.end()])
        value = _unbracket(re.split(r"\s+/\s+|;|\n", text[m.end():end])[0])
        if kind == "model":
            qty = QTY_LOOSE.search(value)
            value = value[:qty.start()] if qty and qty.start() else value
        if kind == "nuoc":
            value = value.split("(")[0]
        value = value.strip(" ,.–-")
        if not value:
            continue
        qualifier = (m.group(3) or "").strip().lower()
        if kind in ("hang", "both"):
            maker, country = _split_country(value)
            if maker:
                out.append(("hang", maker, qualifier))
            if country:
                out.append(("nuoc", country, qualifier))
        else:
            out.append((kind, value, qualifier))
    return out


def _col_fields(line: dict, seg: Optional[int] = None) -> list[tuple[str, str, str]]:
    """Model / maker / country taken from the table's own columns."""
    cols = line.get("cols") or {}
    out = []
    for key in ("model", "maker", "country"):
        parts = _segments(cols.get(key, ""))
        if len(parts) > 1:
            parts = [parts[seg]] if seg is not None and seg < len(parts) else []
        value = parts[0] if parts else ""
        if not value:
            continue
        if key == "model":
            out.append(("model", value, ""))
        elif key == "maker" and cols.get("joint"):
            maker, country = _split_country(value)
            out += [(k, v, "") for k, v in (("hang", maker), ("nuoc", country)) if v]
        elif key == "maker":
            out.append(("hang", _split_country(value)[0] or value, ""))
        elif not cols.get("joint"):
            out.append(("nuoc", value, ""))
    return out


def _check_fields(target: dict, keys: dict, found: list[tuple[str, str, str]], doc_key: str, warnings: list[str], who: str,
                  own_key: Optional[str] = None) -> None:
    """Document values replace the AI's; an AI value the document never mentions is dropped. With own_key (the item's own
    text), a value written only elsewhere in the file (the main device's maker copied onto a reagent, a sub-part's model
    put on its parent) is dropped too."""
    doc = {}
    for kind, value, _ in found:
        doc.setdefault(kind, value)
    for kind, key in keys.items():
        value = (target.get(key) or "").strip()
        if doc.get(kind):
            if _norm_key(value) != _norm_key(doc[kind]):
                target[key] = doc[kind]
        elif value and doc_key and _norm_key(value) not in doc_key:
            warnings.append(f"{who}: “{value}” không có trong file – đã bỏ, kiểm tra lại.")
            target[key] = ""
        elif value and own_key is not None and _norm_key(value) not in own_key:
            target[key] = ""


def _field_lines(group: dict, lines: list[dict]) -> list[dict]:
    """The group's own row plus the unnumbered lines right after it that still describe the device (model, maker, quantity)."""
    anchor = group.get("_anchor")
    if anchor is None:
        return []
    out = [anchor]
    for line in lines[anchor["id"]:anchor["id"] + 4]:
        if line["kind"] == "header" or _norm_stt(line["stt"]) or line["spec"] or OTHER_HEADING.search(line["offer"][:80]):
            break
        if not (_labels(line["offer"]) or GROUP_QTY.search(line["offer"]) or ATTR_SEG.match(BULLET.sub("", line["offer"]))):
            break
        out.append(line)
    return out


def _ground_main(group: dict, lines: list[dict], doc_key: str, warnings: list[str]) -> None:
    """Model, maker, country and quantity of the main device from its own row in the document."""
    found = []
    qty = None
    for line in _field_lines(group, lines):
        _set_codes(group, _codes(line["offer"]), line["cols"].get("sn"))
        labels = _labels(line["offer"])
        found += sorted(labels, key=lambda f: bool(f[2]) and not vision.MAIN_BODY.match(f[2]))
        found += _col_fields(line, group.get("_seg"))
        if qty is None and not line["mixed"]:
            m = GROUP_QTY.search(line["offer"])
            if m:
                qty = (float(m.group(1)), _unit(m.group(2)) if m.group(2) and re.fullmatch(UNITS, _unit(m.group(2))) else "")
            elif group.get("_seg") is not None and group["_seg"] < len(line["qtys"]):
                qty = line["qtys"][group["_seg"]]
            elif line.get("qty"):
                qty = line["qty"]
    if qty is None and not group.get("so_luong") and group.get("_anchor") is not None:
        m = GROUP_QTY.search(group["_anchor"]["text"])
        qty = (float(m.group(1)), _unit(m.group(2)) if m.group(2) and re.fullmatch(UNITS, _unit(m.group(2))) else "") if m else None
    if qty:
        group["so_luong"] = qty[0]
        group["don_vi"] = qty[1] or group.get("don_vi")
    _check_fields(group, {"model": "model", "hang": "hang_sx", "nuoc": "nuoc_sx"}, found, doc_key, warnings,
                  f"Danh mục “{group.get('ten_hang')}”")
    group["_components"] = [f for f in found if f[2] and not vision.MAIN_BODY.match(f[2])]


DEVICE_SN = re.compile(r"(?i)^\W*(?:số\s*)?(?:serial|seri|s\s*/\s*n|sn)(?![^\W\d_])([^:：]{0,40})[:：]")


def _device_serials(group: dict, positions: list[dict]) -> None:
    """"1.10. Device serial: …" / "Shared device serial: …": a numbered line of the group's own list, or one naming the
    device, that holds only serials gives the device's serials."""
    if group.get("sn_doc") or not group.get("_region"):
        return
    lines = {positions[i]["line"]["id"]: positions[i]["line"] for i in group["_region"]}
    for line in (lines[k] for k in sorted(lines)):
        m = DEVICE_SN.match(line["offer"])
        if m and (_norm_stt(line["stt"]) or re.search(r"(?i)máy|thiết\s*bị|chung", m.group(1))):
            sns = sn_list(line["offer"][m.end():])
            if sns:
                group["sn_doc"] = sns
                return


def _set_codes(target: dict, codes: dict, sn_cell: Optional[str] = None) -> None:
    """REF / LOT go into the certificate; serials from the request only become a reviewer note (sn_doc)
    to check against the labels later – the certificate prints the serials read from the photos."""
    for key in ("ref", "lot"):
        if codes.get(key) and not target.get(key):
            target[key] = codes[key]
    sns = codes.get("sn") or sn_list(sn_cell or "")
    if sns and not target.get("sn_doc"):
        target["sn_doc"] = sns


def _acc_text(positions: list[dict], p: dict) -> str:
    """The item's segment plus the following segments of the same cell that still describe it, and the unnumbered
    lines right below it that only hold its labelled fields ("Model: …", "+ Manufacturer: …")."""
    segs = [p["seg"]]
    first = next((q["pos"] for q in positions if q["line"] is p["line"]), None)
    line = p["line"]
    for nxt in positions[p["pos"] + 1:]:
        if nxt["line"] is not line:
            if (nxt["line"]["id"] == line["id"] + 1 and nxt["idx"] == 0 and not nxt["line"]["stt"] and nxt["line"]["kind"] == "p"
                    and ATTR_SEG.match(BULLET.sub("", nxt["seg"])) and not GROUP_QTY.search(nxt["seg"])):
                line = nxt["line"]
                segs.append(nxt["seg"])
                continue
            break
        if (BULLET.match(nxt["seg"]) and not ATTR_SEG.match(BULLET.sub("", nxt["seg"]))
                or (_read_qty(nxt["seg"]) and not QTY_ONLY.match(nxt["seg"]))
                or (not _is_attr(nxt["seg"]) and _inline_part(positions, nxt, first))):
            break
        segs.append(nxt["seg"])
    return " / ".join(segs)


def _ground_accessories(group: dict, positions: list[dict], warnings: list[str], doc_key: str = "") -> None:
    """Re-derive quantity, nesting and model/maker/country of each accessory from the source text, and drop rows taken
    from spec sections or that are the main device itself."""
    if not positions:
        return
    parent_of = _group_children(positions)
    region = group.get("_region")
    anchor = group.get("_anchor")
    kept, details = [], []
    claimed = set()
    doc_tokens = _tokens(" ".join({id(p["line"]): p["line"]["text"] for p in positions}.values()))
    for acc in group.get("phu_kien") or []:
        name = BULLET.sub("", acc.get("ten") or "")
        found = _locate(acc, positions, region, taken=claimed)
        if found and found["line"]["spec"]:
            found = _locate(acc, positions, region, config_only=True, taken=claimed)
            if not found:
                warnings.append(f"Bỏ “{acc.get('ten')}”: dòng này thuộc phần thông số kỹ thuật, không phải cấu hình cung cấp.")
                continue
        if not found:
            # a name spanning several ";"-separated segments is never located; judge it by the whole lines that contain it
            key = _norm_key(name)
            sources = {id(p["line"]): p["line"] for p in positions if len(key) >= 8 and key in _norm_key(p["line"]["offer"])}
            if sources and all(line["spec"] for line in sources.values()):
                warnings.append(f"Bỏ “{acc.get('ten')}”: dòng này thuộc phần thông số kỹ thuật, không phải cấu hình cung cấp.")
                continue
            tokens = _tokens(name)
            if tokens and len(tokens & doc_tokens) < 0.5 * len(tokens):
                warnings.append(f"Bỏ “{name}”: AI tự thêm, file không có thành phần này – kiểm tra lại.")
                continue
        if found and _spec_detail(positions, found) and _at_head(name, found["seg"]):
            details.append(name)
            continue
        if (found and found["idx"] == 0 and not found["line"].get("qty") and _at_head(name, found["seg"])
                and CONFIG_INTRO.search(found["line"]["offer"])):
            warnings.append(f"Bỏ “{name}” khỏi thiết bị đi kèm: đó là dòng mô tả cấu hình của thiết bị chính.")
            continue
        if (found and anchor is not None and found["line"] is anchor and (found["idx"] == 0 or group.get("_seg") is not None)
                and _at_head(name, found["seg"])):
            warnings.append(f"Bỏ “{name}” khỏi thiết bị đi kèm: đó chính là thiết bị chính của danh mục.")
            continue
        acc["_pos"] = found["pos"] if found else None
        if found:
            claimed.add(found["pos"])
            group.setdefault("_acc_lines", set()).add(found["line"]["id"])
            qty = _qty_at(positions, found, name) or _inline_qty(found)
            if qty:
                acc["sl"], unit = qty
                acc["don_vi"] = unit if 0 < len(unit) <= 12 else acc.get("don_vi")
            elif found["idx"] == 0 and found["line"].get("unit") and _at_head(name, found["seg"]):
                acc["don_vi"] = found["line"]["unit"]
            if not found["line"].get("mixed"):
                at_head = _at_head(name, found["seg"])
                text = _acc_text(positions, found) if at_head else found["seg"]
                cols = found["line"]["cols"] if found["idx"] == 0 and at_head else {}
                fields = (_labels(text) if at_head else []) + (_col_fields(found["line"]) if cols else [])
                seg_name = re.split(r"[:：]", BULLET.sub("", found["seg"]), 1)[0]
                if _norm_key(acc.get("model") or "") in {_norm_key(n) for n in (name, seg_name) for n in (n, re.sub(r"\([^)]*\)", "", n))}:
                    acc["model"] = ""
                _check_fields(acc, {"model": "model", "hang": "hang", "nuoc": "nuoc"}, fields, doc_key, warnings, f"“{name}”",
                              own_key=_norm_key(" / ".join([text, *cols.values()])))
                consumable = _consumable(text)
                if at_head:
                    _set_codes(acc, _codes(text), found["line"]["cols"].get("sn") if found["idx"] == 0 else None)
                if consumable and acc.get("model") and not acc.get("ref") and not acc.get("ky_ma_hieu"):
                    acc["ky_ma_hieu"] = acc["model"]
                if any(f[0] == "model" for f in fields) and not consumable and not is_main_body(acc, group):
                    acc["co_tem"] = True
                elif consumable:
                    acc["co_tem"] = False
        kept.append(acc)
    if details:
        warnings.append(f"Bỏ {len(details)} dòng cấu hình chi tiết ({', '.join(f'“{d}”' for d in details)}): mô tả thành phần phía trên, "
                        "không phải thành phần riêng – kiểm tra lại.")
    _add_listed_parts(group, positions, parent_of, kept, warnings)
    by_pos = {a["_pos"]: a for a in kept if a["_pos"] is not None}
    for header_pos in sorted(set(parent_of.values())):
        if header_pos in by_pos or not any(parent_of.get(a["_pos"]) == header_pos for a in kept):
            continue
        if positions[header_pos]["line"]["id"] in group.get("_anchor_ids", ()):
            continue
        seg = positions[header_pos]["seg"]
        qty = _qty_at(positions, positions[header_pos])
        if not (qty or LIST_HEADER.search(seg)) or len(_tokens(seg) & _tokens(group.get("ten_hang"))) >= 0.6 * max(1, len(_tokens(group.get("ten_hang")))):
            continue
        header = {
            "ten": re.sub(r"(?i)\s*(?:bao\s+)?gồm$", "", re.split(r"[:：(,]|\s+(?:bao\s+)?gồm\b", re.sub(r"^\d+(?:\.\d+)*\.?\s+", "", BULLET.sub("", seg)), 1)[0].strip()), "ghi_chu": "", "sl": qty[0] if qty else 1,
            "don_vi": qty[1] if qty and len(qty[1]) <= 12 else "bộ", "co_tem": False, "ky_ma_hieu": "",
            "model": "", "hang": "", "nuoc": "", "_pos": header_pos,
        }
        first = next(i for i, a in enumerate(kept) if parent_of.get(a["_pos"]) == header_pos)
        kept.insert(first, header)
        by_pos[header_pos] = header
    for acc in kept:
        acc["_parent"] = by_pos.get(parent_of.get(acc["_pos"]))
    for parent in {id(a["_parent"]): a["_parent"] for a in kept if a["_parent"] is not None}.values():
        if (parent.get("sl") or 1) <= 1 or GROUP_HEADER.search(positions[parent["_pos"]]["seg"]):
            continue
        children = [a for a in kept if a["_parent"] is parent]
        if len(children) > 1 and sum(a.get("sl") or 0 for a in children) == parent.get("sl"):
            parent["_breakdown"] = True
            continue
        for acc in children:
            warnings.append(
                f"“{BULLET.sub('', acc.get('ten') or '')}” là thành phần của “{parent.get('ten')}” ({_fmt(parent.get('sl'))} {parent.get('don_vi')}) – "
                "đã hiểu số lượng ghi là cho mỗi một bộ, kiểm tra lại nếu đó là tổng."
            )
    group["phu_kien"] = kept


def _inline_qty(p: dict) -> Optional[tuple[float, str]]:
    """"+ ALT: 0,25 box" inside a cell: fractional counts and any short unit word are allowed there."""
    if not (p["idx"] > 0 or BULLET.match(p["seg"])):
        return None
    m = INLINE_QTY.search(re.sub(r"(?i)^\s*(?:[-–+•*]\s*)?chủng\s*loại\s*[:：]", "", p["seg"]))
    return (float(m.group(1).replace(",", ".")), m.group(2).lower()) if m else None


def _attrs_after(positions: list[dict], p: dict) -> list[str]:
    out = []
    for q in positions[p["pos"] + 1:]:
        if q["line"] is not p["line"] or not _is_attr(q["seg"]):
            break
        out.append(BULLET.sub("", q["seg"]))
    return out


def _lot(attrs: list[str]) -> str:
    lots, open_lot = [], False
    for a in attrs:
        m = re.match(r"(?i)\s*(?:số\s*)?lot\s*[:：]\s*(.+)", a)
        if m:
            lots.append(m.group(1).strip())
        elif open_lot and not ATTR_SEG.match(a):
            lots.append(a.strip())
            continue
        open_lot = bool(m)
    return "; ".join(lots)


def _add_listed_parts(group: dict, positions: list[dict], parent_of: dict[int, int], kept: list[dict], warnings: list[str]) -> None:
    """Every part listed under an extracted item in the source ("+ LabStrip U11 Plus GL: 01 box / Lot number: 3168") becomes a row,
    also the ones the model skipped, and each row gets the LOT written under it."""
    by_pos = {}
    for acc in list(kept):
        if acc.get("_pos") is None:
            continue
        twin = by_pos.get(acc["_pos"])
        if twin is not None and _norm_key(BULLET.sub("", twin.get("ten") or "")) == _norm_key(BULLET.sub("", acc.get("ten") or "")):
            kept.remove(acc)
            continue
        by_pos.setdefault(acc["_pos"], acc)

    def root(pos):
        seen = set()
        while pos in parent_of and pos not in seen:
            seen.add(pos)
            pos = parent_of[pos]
            if pos in by_pos:
                return pos
        return None

    added = 0
    for p in positions:
        pos = p["pos"]
        # parts written inside the extracted item's own cell, and bulleted rows right under an extracted item that announces
        # them ("Dialyzer, each including:" / "+ Dialyzer - A1000-10; REF: …"); other separate rows are the model's job
        if p["line"]["spec"] or pos in by_pos or root(pos) is None:
            continue
        in_cell = p["idx"] > 0 and positions[root(pos)]["line"] is p["line"]
        listed_row = (p["idx"] == 0 and BULLET.match(p["seg"]) and parent_of.get(pos) in by_pos
                      and LIST_HEADER.search(positions[parent_of[pos]]["line"]["offer"]))
        if not (in_cell or listed_row):
            continue
        text = BULLET.sub("", p["seg"])
        attrs = _attrs_after(positions, p)
        body = re.sub(r"(?i)^\s*chủng\s*loại\s*[:：]\s*", "", text)
        name = re.split(r"[:：]", ATTR_SPLIT.split(body, 1)[0], 1)[0].strip(" ,.;")
        if len(_tokens(name)) == 0 or GROUP_HEADER.search(text) or _spec_detail(positions, p):
            continue
        qty = INLINE_QTY.search(" / ".join([body] + attrs).replace(name, "", 1))
        fields = {k: v.strip(" /") for k, v, _ in reversed(_labels(" / ".join([body] + attrs)))}
        consumable = any(_consumable(a) for a in attrs)
        acc = {
            "ten": name, "ghi_chu": "", "sl": float(qty.group(1).replace(",", ".")) if qty else 1,
            "don_vi": qty.group(2).lower() if qty else "cái", "co_tem": bool(fields.get("model")) and not consumable,
            "ky_ma_hieu": "", "model": fields.get("model", ""), "hang": fields.get("hang", ""), "nuoc": fields.get("nuoc", ""),
            "_pos": pos,
        }
        if not qty and p["idx"] == 0 and p["line"].get("qty"):
            acc["sl"], acc["don_vi"] = p["line"]["qty"]
        _set_codes(acc, _codes(" / ".join([body] + attrs)))
        parent = by_pos[parent_of[pos]] if parent_of.get(pos) in by_pos else None
        anchor = parent if parent is not None else by_pos[root(pos)]
        at = kept.index(anchor) + 1
        while at < len(kept) and kept[at].get("_pos") is not None and kept[at]["_pos"] < pos and root(kept[at]["_pos"]) is not None:
            at += 1
        kept.insert(at, acc)
        by_pos[pos] = acc
        added += 1
    for acc in kept:
        if acc.get("_pos") is None:
            continue
        lot = _lot(_attrs_after(positions, positions[acc["_pos"]]))
        if lot and len(lot) > len(acc.get("lot") or ""):
            acc["lot"] = lot
    if added:
        warnings.append(f"Đã thêm {added} thành phần con có trong file nhưng AI bỏ sót – kiểm tra lại phân cấp và số lượng.")


def _label_components(group: dict) -> None:
    """A main-device label naming a component ("Model (recorder): EP830-12") means that component carries the label."""
    for qualifier in dict.fromkeys(f[2] for f in group.get("_components") or []):
        want = _tokens(qualifier)
        acc = next((a for a in group.get("phu_kien") or [] if want and want <= _tokens(BULLET.sub("", a.get("ten") or ""))
                    and not is_main_body(a, group)), None)
        if acc is None:
            continue
        acc["co_tem"] = True
        for kind, value, q in group["_components"]:
            if q == qualifier and not acc.get(kind):
                acc[kind] = value


def _nest_quantities(group: dict) -> None:
    """Turn per-line quantities into per-unit totals by multiplying through each "each machine includes" parent;
    a parent whose children add up to its own count ("Probe: 03 units, including" + three probes) only groups them."""
    for acc in group.get("phu_kien") or []:
        parents, node, seen = [], acc.get("_parent"), {id(acc)}
        while node is not None and id(node) not in seen:
            parents.insert(0, node)
            seen.add(id(node))
            node = node.get("_parent")
        factors = [p for p in parents if not p.get("_breakdown")]
        total = acc.get("sl") or 0
        for parent in factors:
            total *= parent.get("sl") or 1
        acc["sl_moi_may"] = total
        acc["cong_thuc"] = " × ".join(f"{_fmt(p.get('sl') or 1)} {p.get('don_vi') or 'cái'}" for p in factors + [acc]) if factors else ""
        name = BULLET.sub("", (acc.get("ten") or "").strip())
        acc["ten"] = ("", "- ", "+ ")[min(2, len(parents))] + name
    for acc in group.get("phu_kien") or []:
        for key in ("_parent", "_pos", "_breakdown"):
            acc.pop(key, None)


def _anchor(group: dict, positions: list[dict], taken: set) -> Optional[dict]:
    """The document row a group came from: its name (or model) matches, preferring the AI's STT and rows no other group took."""
    name = _tokens(BULLET.sub("", group.get("ten_hang") or ""))
    model = _norm_key(group.get("model"))
    want = _norm_stt(group.get("stt"))
    # a device listed both in a summary table and in the configuration table: the row its "CONFIGURATION" follows is the one
    lines = list({id(p["line"]): p["line"] for p in positions}.values())
    configured = {lines[i]["id"] for i in range(len(lines))
                  if any(re.search(r"(?i)^\W*cấu\s*hình\b", l["offer"]) for l in lines[i + 1:i + 3])}
    best, best_score = None, float("-inf")
    for p in positions:
        line = p["line"]
        head = _head(p["seg"])
        overlap = len(name & head) / len(name) if name else 0
        has_model = len(model) >= 3 and (model in _norm_key(line["offer"]) or model in _norm_key(line["cols"].get("model")))
        if overlap < 0.6 and not has_model:
            continue
        stt = _norm_stt(line["stt"])
        score = (max(overlap, 0.6) + 0.2 * len(name & head) / max(1, len(head)) + (0.5 if want and stt == want else 0)
                 + (0.3 if not line["spec"] else 0) + (0.2 if p["idx"] == 0 else 0) + (0.3 if has_model else 0)
                 + (0.1 if stt else 0) + (0.3 if line["id"] in configured else 0) - (2 if line["id"] in taken else 0))
        if score > best_score:
            best, best_score = p, score
    return best["line"] if best else None


def _device_row(line: dict) -> bool:
    """A numbered table row with its own model and quantity: a device of its own, not a configuration line."""
    return (line["kind"] == "row" and not line["spec"] and bool(_norm_stt(line["stt"]))
            and bool(line["qty"] or _read_qty(line["offer"]))
            and bool(line["cols"].get("model") or any(f[0] == "model" for f in _labels(line["offer"]))))


DEVICE_HEADING = re.compile(r"(?i)^\s*(?:danh\s*mục|thiết\s*bị|hạng\s*mục|mục)\s*(?:số\s*)?\d+[a-z]?\s*[:.)–-]")


def _device_heading(line: dict) -> bool:
    """A paragraph "Group 2: Device …, Model: …, Quantity: 01 unit" opening a device of its own."""
    return (line["kind"] == "p" and not line["spec"] and bool(_norm_stt(line["stt"]) or DEVICE_HEADING.match(line["offer"]))
            and bool(GROUP_QTY.search(line["offer"])) and any(f[0] == "model" for f in _labels(line["offer"])))


def _line_count(line: dict) -> Optional[float]:
    m = GROUP_QTY.search(line["offer"])
    if m:
        return float(m.group(1))
    qty = line["qty"] or _read_qty(line["offer"])
    return qty[0] if qty else None


def _sibling(a: dict, b: dict, lines: list[dict]) -> bool:
    """Whether row b is numbered at the same outline level as row a (or above it), so it cannot be a part of a."""
    def level(stt):
        s = _norm_stt(stt)
        return None if not s else ("letter" if s.isalpha() else len(s.split(".")))
    la, lb = level(a["stt"]), level(b["stt"])
    if la is None or lb is None:
        return False
    between = lines[a["id"]:b["id"] - 1]
    if any(OTHER_HEADING.search(l["offer"][:80]) for l in between):
        return False
    section = any(re.fullmatch(r"[IVX]+\.?", l["stt"].strip()) for l in between)
    if lb == "letter":
        return la == "letter" or section
    return lb <= (1 if la == "letter" else la)


def _split_groups(groups: list[dict], positions: list[dict], lines: list[dict], warnings: list[str]) -> list[dict]:
    """Undo the AI folding several devices into one group: a row listing N names/models/quantities is N devices,
    and a numbered sibling row with its own model and quantity is a device of its own."""
    out = []
    anchors = {id(g["_anchor"]) for g in groups if g.get("_anchor") is not None}
    for group in groups:
        anchor = group.get("_anchor")
        if anchor is not None and len(anchor["qtys"]) > 1:
            names = [s for s in _segments(anchor["offer"]) if not s.startswith("(")]
            models = _segments(anchor["cols"].get("model", ""))
            if len(names) == len(models) == len(anchor["qtys"]):
                mine = [i for i, m in enumerate(models) if _norm_key(m) == _norm_key(group.get("model"))]
                if len(mine) == 1:
                    group["_seg"] = mine[0]
                    out.append(group)
                    continue
                for i, (name, model) in enumerate(zip(names, models)):
                    out.append(dict(group, ten_hang=name, model=model, so_luong=0, _seg=i,
                                    phu_kien=list(group.get("phu_kien") or []) if i == 0 else []))
                warnings.append(f"STT {_norm_stt(anchor['stt'])} ghi {len(names)} thiết bị trên cùng một dòng – đã tách thành {len(names)} danh mục, kiểm tra lại.")
                continue
            warnings.append(f"STT {_norm_stt(anchor['stt'])} có thể ghi nhiều thiết bị trên cùng một dòng – kiểm tra lại số danh mục.")
        out.append(group)
        if anchor is None:
            continue
        current, accs = group, list(group.get("phu_kien") or [])
        group["phu_kien"] = []
        for acc in accs:
            p = _locate(acc, positions)
            row = p["line"] if p and p["idx"] == 0 else None
            if row is not None and row is not current["_anchor"] and _device_row(row) and _sibling(current["_anchor"], row, lines):
                if id(row) in anchors:
                    continue
                current = {"stt": _norm_stt(row["stt"]), "ten_hang": BULLET.sub("", acc.get("ten") or ""), "mo_ta": "",
                           "model": acc.get("model", ""), "ky_ma_hieu": acc.get("ky_ma_hieu", ""), "nhan_hieu": "",
                           "hang_sx": acc.get("hang", ""), "nuoc_sx": acc.get("nuoc", ""), "chu_so_huu": "",
                           "so_luong": acc.get("sl") or 0, "don_vi": acc.get("don_vi", ""), "phu_kien": [], "_anchor": row}
                anchors.add(id(row))
                warnings.append(f"“{current['ten_hang']}” (STT {current['stt']}) có model và số lượng riêng – đã tách khỏi “{group.get('ten_hang')}” thành danh mục riêng.")
                out.append(current)
                continue
            current["phu_kien"].append(acc)
    return out


def _assign_regions(groups: list[dict], positions: list[dict], lines: list[dict]) -> None:
    """Each segment belongs to the group whose row (or repeated heading with the same STT) is the nearest one above it."""
    for group in groups:
        ids = set()
        anchor = group.get("_anchor")
        if anchor is not None:
            ids.add(anchor["id"])
            stt = _norm_stt(group.get("stt"))
            own = _segments(anchor["offer"])
            names = [n for n in (_tokens(group.get("ten_hang")), _head(own[0]) if own else set()) if n]
            for line in lines:
                segs = _segments(line["offer"])
                if (stt and not line["spec"] and segs and _norm_stt(line["stt"]) == stt
                        and any(len(n & _head(segs[0])) >= 0.6 * len(n) for n in names)):
                    ids.add(line["id"])
        group["_anchor_ids"] = ids
        group["_region"] = set()
    owners: list[dict] = []
    for p in positions:
        hits = [g for g in groups if p["line"]["id"] in g["_anchor_ids"]]
        if hits:
            owners = hits
        for group in owners:
            group["_region"].add(p["pos"])


def _listed_in(group: dict, earlier: list[dict]) -> Optional[dict]:
    """The AI sometimes also turns the numbered configuration rows of a device (1.1, 1.2 …) into devices of their own:
    a "device" that is already an accessory of an earlier device, with no model of its own, is that accessory."""
    key = _norm_key(BULLET.sub("", group.get("ten_hang") or ""))
    model = _norm_key(group.get("model"))
    if len(key) < 4:
        return None
    for owner in earlier:
        for acc in owner.get("phu_kien") or []:
            name = _norm_key(BULLET.sub("", acc.get("ten") or ""))
            same = name == key or (min(len(name), len(key)) >= 8 and (name.startswith(key) or key.startswith(name)))
            if same and model in ("", _norm_key(owner.get("model")), _norm_key(acc.get("model"))):
                return owner
    return None


ORG = re.compile(r"(?i)(?<![^\W\d_])(?:công\s*ty|cty|bệnh\s*viện|trung\s*tâm|viện|sở|ban|chi\s*nhánh|tập\s*đoàn|liên\s*danh|"
                 r"phòng\s*khám|trường|cục|[uủ]y\s*ban|văn\s*phòng|doanh\s*nghiệp|hợp\s*tác\s*xã|nhà\s*máy|hộ\s*kinh\s*doanh|"
                 r"co\.?|ltd|jsc|corp(?:oration)?|inc|company|hospital|limited|group|gmbh)(?![^\W\d_])")
REQUESTER = re.compile(r"(?i)(?:(?:đơn\s*vị|bên|người)\s*yêu\s*cầu(?:\s*giám\s*định)?\s*[:：]\s*|"
                       r"(?:phiếu|giấy|văn\s*bản|công\s*văn)\s*(?:đề\s*nghị\s*|yêu\s*cầu\s*)[^:;|]{0,40}?\s+của\s+)"
                       r"((?:công\s*ty|cty|bệnh\s*viện|trung\s*tâm|liên\s*danh|chi\s*nhánh)[^;,(|]+?)\s*(?=\s+ngày|[;,(|]|$)")
FULL_DATE = re.compile(r"(?i)\b\d{1,2}\s*[/.-]\s*\d{1,2}\s*[/.-]\s*\d{2,4}\b|ngày\s*\d{1,2}\s*tháng\s*\d{1,2}\s*năm\s*\d{4}")


def _check_info(result: dict, lines: list[dict], doc_key: str, warnings: list[str]) -> None:
    """Certificate number, requester and date are taken only when the file states them in full: a blank date
    ("day __, November 2026") or a requester that is not an organisation (the tender name) is left empty with a warning,
    never completed by guessing."""
    if not lines:
        return
    so = (result.get("so_chung_thu") or "").strip()
    if so and _norm_key(so) not in doc_key:
        warnings.append(f"Số chứng thư “{so}” không có trong file – đã bỏ, kiểm tra lại.")
        result["so_chung_thu"] = ""
    ngay = (result.get("ngay") or "").strip()
    if ngay and not FULL_DATE.search(ngay):
        warnings.append(f"Ngày “{ngay}” trong file chưa ghi đủ ngày/tháng/năm – đã để trống, điền tay.")
        result["ngay"] = ""
    don_vi = (result.get("don_vi_yeu_cau") or "").strip()
    if don_vi and (not ORG.search(don_vi) or _norm_key(don_vi) not in doc_key):
        warnings.append(f"Đơn vị yêu cầu “{don_vi}” không phải tên một đơn vị trong file – đã bỏ, kiểm tra lại.")
        result["don_vi_yeu_cau"] = don_vi = ""
    named = {}
    for line in lines:
        for m in REQUESTER.finditer(line["text"]):
            named.setdefault(_norm_key(m.group(1)), (m.group(1).strip(), line["id"]))
    # the file naming its requester ("Request … from Company X", "Requester: X") outranks the AI's pick
    if len(named) == 1 and _norm_key(don_vi) not in named:
        (value, line_id), = named.values()
        result["don_vi_yeu_cau"] = value
        warnings.append(f"Đơn vị yêu cầu lấy từ dòng {line_id}: “{value}”" + (f" (AI đọc “{don_vi}”)" if don_vi else "") + " – kiểm tra lại.")


def _split_name(acc: dict, warnings: list[str]) -> bool:
    """An item named after its whole cell ("Reagent X; Reference: …; Lot No.: …", "Printer / Model: …") keeps only its name;
    the labelled fields are read back from the document when the item is located. A "name" that is only a labelled field
    ("Model: Dental Chair 5000E", "Manufacturer: Sirona") is no component at all: False drops it."""
    name = acc.get("ten") or ""
    segs = _segments(name)
    bare = BULLET.sub("", name)
    if (ATTR_SEG.match(bare) and not CODE_ROW.match(bare)) and len(_segments(bare)) == 1:
        warnings.append(f"Bỏ “{name}”: đây là thông tin (model/hãng/xuất xứ) của thiết bị, không phải thành phần.")
        return False
    if len(segs) < 2 or not any(ATTR_SEG.match(BULLET.sub("", seg)) for seg in segs[1:]):
        return True
    head = segs[0]
    if ATTR_SEG.match(BULLET.sub("", head)) or not re.search(r"[^\W\d_]{2,}", head):
        warnings.append(f"“{name}”: AI không đọc được tên thiết bị, chỉ có các thông số – kiểm tra lại.")
        return True
    bullet = BULLET.match(name)
    acc["ten"] = (bullet.group(0) if bullet and not BULLET.match(head) else "") + head
    return True


def _clean(result: dict, lines: Optional[list[dict]] = None) -> dict:
    warnings = result["canh_bao"] = []
    lines = lines or []
    positions = _positions(lines)
    doc_key = _norm_key(" ".join(line["text"] for line in lines))
    grounded, taken = [], set()
    kept_groups: list[dict] = []
    _check_info(result, lines, doc_key, warnings)
    for group in result.get("danh_muc", []):
        group["phu_kien"] = [acc for acc in group.get("phu_kien") or [] if _split_name(acc, warnings)]
        owner = _listed_in(group, kept_groups)
        if owner is not None:
            warnings.append(f"Bỏ danh mục “{group.get('ten_hang')}”: đã là phụ kiện của “{owner.get('ten_hang')}”.")
            continue
        kept_groups.append(group)
    for group in kept_groups:
        anchor = _anchor(group, positions, taken) if positions else None
        if anchor is not None and anchor["spec"]:
            warnings.append(f"Bỏ danh mục “{group.get('ten_hang')}”: lấy từ phần thông số kỹ thuật, không phải thiết bị được chào.")
            continue
        if anchor is not None and anchor.get("aside"):
            warnings.append(f"Bỏ danh mục “{group.get('ten_hang')}”: nằm trong bảng phụ tùng/linh kiện thay thế, không phải thiết bị được giám định.")
            continue
        group["_anchor"] = anchor
        if anchor is not None:
            taken.add(anchor["id"])
            if _norm_stt(anchor["stt"]):
                group["stt"] = _norm_stt(anchor["stt"])
        grounded.append(group)
    merged = []
    for group in _split_groups(grounded, positions, lines, warnings):
        same = next((g for g in merged if _ident(g) and _ident(g) == _ident(group) and _norm_stt(g.get("stt")) == _norm_stt(group.get("stt"))
                     and g.get("_seg") == group.get("_seg")), None)
        if same:
            if len(group.get("phu_kien") or []) > len(same.get("phu_kien") or []):
                same["phu_kien"] = group.get("phu_kien") or []
            warnings.append(f"Tài liệu nhắc lại thiết bị chính “{group.get('ten_hang')}” nhiều lần – đã gộp thành một danh mục.")
            continue
        merged.append(group)
    result["danh_muc"] = merged
    _assign_regions(merged, positions, lines)
    for group in merged:
        _ground_main(group, lines, doc_key, warnings)
        group["so_luong"] = max(0, int(round(group.get("so_luong") or 0)))
        group["don_vi"] = _unit(group.get("don_vi"))
        if docgen.short_brand(group.get("hang_sx")) == "" and (group.get("hang_sx") or "").strip():
            group["nuoc_sx"] = group.get("nuoc_sx") or group["hang_sx"]
            brand = group.get("nhan_hieu") or ""
            group["hang_sx"] = brand if docgen.short_brand(brand) else ""
        if " / " in (group.get("ten_hang") or "") and group.get("_seg") is None:
            warnings.append(f"Danh mục “{group.get('ten_hang')}” có thể gồm nhiều thiết bị – kiểm tra lại.")
        _ground_accessories(group, positions, warnings, doc_key)
        _device_serials(group, positions)
        _label_components(group)
        _nest_quantities(group)
        codes_only = [a for a in group.get("phu_kien", []) if CODE_ROW.match(BULLET.sub("", a.get("ten") or ""))]
        for acc in codes_only:
            group["phu_kien"].remove(acc)
            text = " ".join(str(acc.get(k) or "") for k in ("ten", "ghi_chu", "model"))
            sns = sn_list(text.split(":", 1)[-1]) if DEVICE_SN.match(BULLET.sub("", text)) else []
            if sns and not group.get("sn_doc"):
                group["sn_doc"] = sns
        for acc in group.get("phu_kien", []):
            if is_main_body(acc, group):
                acc["co_tem"] = False
            qty = acc.get("sl_moi_may") or 0
            if qty <= 0:
                warnings.append(
                    f"{(acc.get('ten') or '').strip().lstrip('-+ ')}: file không ghi rõ số lượng, tạm để 1 – kiểm tra lại ở bước 2."
                )
                qty = 1
            acc["sl_moi_may"] = int(qty) if float(qty).is_integer() else qty
            acc["ghi_chu"] = (acc.get("ghi_chu") or "").strip().strip("()")
            acc["don_vi"] = _unit(acc.get("don_vi"))
    used = set()
    for group in merged:
        used |= group["_anchor_ids"] | group.get("_acc_lines", set())
    # a summary table listing the same devices again ("TT | TT HSMT | Device name") is not a missed device, unless it
    # states a different count: then it is a second equipment group of the same model
    models = {}
    for g in merged:
        if len(_norm_key(g.get("model"))) >= 3:
            models.setdefault(_norm_key(g.get("model")), set()).add((g["so_luong"], _norm_stt(g.get("stt"))))
    for line in lines:
        if line["id"] in used:
            continue
        row, heading = _device_row(line), _device_heading(line)
        if not (row or heading):
            continue
        seen = _norm_key(line["offer"] + " " + (line["cols"].get("model") or ""))
        same = set().union(*(n for m, n in models.items() if m in seen))
        qty = _line_count(line)
        if same and (qty is None or (row and qty in {n for n, _ in same}) or (_norm_stt(line["stt"]), qty) in same):
            continue
        counts = bool(same)
        name = re.split(r"[,:(]", _segments(line["offer"])[0])[0].strip() if _segments(line["offer"]) else ""
        where = f"STT {_norm_stt(line['stt'])}" if _norm_stt(line["stt"]) else f"[L{line['id']}]"
        if counts:
            warnings.append(f"Dòng {where} “{name}” là một danh mục riêng (cùng model, số lượng {qty:g}) nhưng đã bị gộp hoặc không có trong kết quả – kiểm tra lại số danh mục.")
        elif row:
            warnings.append(f"Dòng {where} “{name}” có model và số lượng riêng nhưng không có trong kết quả – kiểm tra lại.")
    for group in merged:
        for key in ("_anchor", "_anchor_ids", "_region", "_seg", "_acc_lines", "_components"):
            group.pop(key, None)
    return result


async def _complete(client: httpx.AsyncClient, payload: dict, on_chars: Optional[Callable[[int], None]]) -> tuple[str, str]:
    """Streamed chat completion -> (content, finish_reason); on_chars gets the running answer length."""
    parts, finish, size = [], None, 0
    async with client.stream("POST", f"{config.VISION_BASE_URL}/chat/completions", json={**payload, "stream": True},
                             headers={"Authorization": f"Bearer {config.VISION_API_KEY}"}) as resp:
        if resp.is_error:
            await resp.aread()
            resp.raise_for_status()
        async for raw in resp.aiter_lines():
            if not raw.startswith("data:") or raw[5:].strip() == "[DONE]":
                continue
            choice = (json.loads(raw[5:]).get("choices") or [{}])[0]
            piece = (choice.get("delta") or {}).get("content") or ""
            if piece:
                parts.append(piece)
                size += len(piece)
                if on_chars:
                    on_chars(size)
            finish = choice.get("finish_reason") or finish
    return "".join(parts), finish or ""


async def extract(data: bytes, client: Optional[httpx.AsyncClient] = None,
                  progress: Optional[Callable[[float, int], None]] = None) -> dict:
    """progress(fraction 0..1, attempt 1..3) while the AI writes its answer."""
    lines = await asyncio.to_thread(docx_lines, data)
    answer = await ask(lines, client, progress)
    return {**_clean(answer, lines), "chars": len(document_text(lines))}


def document_text(lines: list[dict]) -> str:
    return "\n".join(f"[L{line['id']}] {line['text']}" for line in lines)


async def ask(lines: list[dict], client: Optional[httpx.AsyncClient] = None,
              progress: Optional[Callable[[float, int], None]] = None) -> dict:
    """The AI's raw JSON answer for the document lines (before grounding)."""
    for line in lines:
        for key in ("offer", "stt", "text"):
            line[key] = unicodedata.normalize("NFC", line[key])
    text = document_text(lines)
    prompt = PROMPT.format(document=text)
    # the JSON answer runs ~0.3 tokens per input char; Vietnamese prompt text ~0.45 tokens/char
    room = config.VISION_MAX_LEN - int(len(prompt) * 0.5) - 512
    if room < 2000:
        raise ValueError("file quá dài để AI đọc một lượt – tách file thành nhiều phần rồi import từng phần")
    payload = {
        "model": config.VISION_MODEL,
        "temperature": 0,
        "max_tokens": min(room, max(6000, int(len(text) * 0.6) + 2000)),
        "messages": [{"role": "user", "content": prompt}],
        "response_format": {"type": "json_schema", "json_schema": {"name": "request", "schema": SCHEMA}},
    }
    own_client = client is None
    client = client or httpx.AsyncClient(timeout=900)
    try:
        error = None
        # the answer is about as long as the document text (measured on the import set: 0.45–1.5x)
        expect = max(3000, len(text))
        for attempt in range(3):
            tick = (lambda n, a=attempt + 1: progress(min(0.97, n / expect), a)) if progress else None
            raw, finish = await _complete(client, payload, tick)
            content = re.sub(r"^```(?:json)?|```$", "", raw.strip()).strip()
            content = re.sub(r'("\s*:\s*-?)0+(\d)', r"\1\2", content)
            try:
                return json.loads(content)
            except json.JSONDecodeError as exc:
                error = exc
                log.warning("import JSON invalid (attempt %d, finish=%s): %s", attempt + 1, finish, exc)
                if finish == "length":
                    if payload["max_tokens"] >= room:
                        raise ValueError("file quá dài để AI đọc một lượt – tách file thành nhiều phần rồi import từng phần")
                    payload["max_tokens"] = room
                else:
                    # frequency/presence penalties break JSON (every key repeats); vary sampling instead
                    payload["temperature"] = 0.3
        raise ValueError(f"AI trả kết quả không hợp lệ sau 3 lần đọc: {error}")
    finally:
        if own_client:
            await client.aclose()
