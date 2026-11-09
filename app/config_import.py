"""Configuration files (technical compliance tables or bid responses) -> CertDraft, read from the document
structure only (no AI, no per-file rules).

  - columns by header meaning: STT, the tender requirement (E-HSMT) and the bidder offer (E-HSDT / "offer"), which is
    the one always read;
  - a machine starts at its header row: the bidder cell lists the title, Model / Brand / Manufacturer… and "Quantity";
    a numbered kit without shared attributes can be identified by its count and following configuration section;
    the STT comes from that row (else from the summary table naming the same goods, else from the file name);
  - sections by heading rows (Roman numeral STT or a short "General requirements" / "Configuration…" / "Technical requirements" line);
    only the configuration section becomes children, its first line ("… with accessories, including:") is the
    machine's own intro;
  - one row = one item, plus further items in the same cell when they carry a list marker or a quantity, or follow an
    intro line of that cell; "Model:", "Manufacturer:"… and notes in brackets are lines of the item before them;
  - levels: an intro ("… includes:") opens a level whose items carry another list marker than the intro
    (STT number, "1.1", dash, "+", Word numbering, none); the group ends with the cell it was opened in, or at the
    first item marked like the intro or like an outer level;
  - the quantity ": 01 unit" is cut from the name and multiplied by the machine count (and by the parent's count under
    "each … includes:"); text after it stays as a note in brackets;
  - the first child is always "Main unit" (a source row "Main unit …" becomes it), with the machine count.
Source lines that cannot be placed go to CertDraft.unplaced.
"""
import re
import unicodedata
import zipfile
from io import BytesIO
from typing import Optional

from docx import Document
from docx.oxml.ns import qn

from .certdraft import CertDraft, Machine, Node, Qty, Source
from .request_import import UNITS, _list_label, _numbering, _ppr_props, _style_props, doc_to_docx

MAIN_INTRO = "Cung cấp bao gồm:"

QTY = re.compile(rf"(?i)\s*[:：]\s*(?:[≥>]=?\s*)?(\d+(?:[.,]\d+)?)\s*({UNITS}(?:\s*/\s*[^\W\d_]+)*)(?![^\W\d_])")
DASH_QTY = re.compile(rf"(?i)\s[-–]\s*(\d+(?:[.,]\d+)?)\s*({UNITS})(?![^\W\d_])")
CELL_QTY = re.compile(rf"(?i)^\s*(\d+(?:[.,]\d+)?)\s*({UNITS}(?:\s*/\s*[^\W\d_]+)*)?\s*\.?\s*$")
TAIL_QTY = re.compile(r"\s*[:：]\s*(0\d|\d{1,3})\s+([^\W\d_]{2,10})\s*\.?\s*$")
MACHINE_QTY = re.compile(rf"(?i)^\W*số\s*lượng[^:：\d]{{0,30}}[:：]?\s*0*(\d+(?:[.,]\d+)?)\s*([^\W\d_]+(?:\s+thống)?)?")
INTRO = re.compile(r"(?i)(?:\bgồm|\bsau|\bkèm\s+theo)\s*:?\s*$|^\W*(?:[^\W\d_]+\s+){0,3}[^\W\d_]+\s*:\s*$")
BARE_INTRO = re.compile(r"(?i)^\W*(?:trong\s+đó\s+)?(?:đã\s+)?(?:bao\s+)?gồm\s*(?:có)?\s*:?\s*$")
EACH = re.compile(r"(?i)\bmỗi\s+(?:[^\s,:;]+\s+){1,3}?(?:bao\s+gồm|gồm|có)\b")
MAIN_BODY = re.compile(r"(?i)^\W*máy\s+chính(?![^\W\d_])")
ATTR = re.compile(r"(?i)^\s*(?:model|ký\s*mã\s*hiệu|mã\s*hiệu|mã\s*hàng|mã\s*sản\s*phẩm|ref|lot|số\s*lô|số\s*lot|s\s*/\s*n|sn|serial|số\s*seri"
                  r"|hãng|nhà\s*sản\s*xuất|cơ\s*sở\s*sản\s*xuất|nước\s*(?:sản\s*xuất|sx|chủ\s*sở\s*hữu)|xuất\s*xứ|nhãn\s*hiệu|nhãn\s*mác"
                  r"|thương\s*hiệu|tên\s*thương\s*mại|chủng\s*loại|năm\s*sản\s*xuất|nsx|hạn\s*sử\s*dụng|cat\.?\s*no|part\s*no)"
                  r"(?![^\W\d_])[^:：]{0,60}[:：]")
HEADER_ATTR = re.compile(r"(?i)^\W*(?:model|ký\s*mã\s*hiệu|mã\s*sản\s*phẩm|nhãn\s*hiệu|hãng|nhà\s*sản\s*xuất|xuất\s*xứ|nước\s*sản\s*xuất"
                         r"|tên\s*thương\s*mại|chủng\s*loại)(?![^\W\d_])[^:：]{0,60}[:：]")
NOTE = re.compile(r"^\s*[(\[](.*)[)\]]\s*$")
# a note about where the item comes from: printed in lower case, like the rest of the line
PROVENANCE = re.compile(r"(?i)^(?:tích\s*hợp|đi\s*kèm|kèm\s*theo|mua|hàng\s*(?:mua|đi\s*kèm|kèm)|phụ\s*kiện|cung\s*cấp|lắp|gắn|đồng\s*bộ|nhập)")
HEADING = re.compile(r"(?i)^\W*(?:[IVX]+|\d+|[A-Z])?[.)]?\s*(?:phần\s+)?(?:phạm\s*vi|danh\s*mục\s*(?:hàng\s*hóa\s*)?cung\s*cấp|yêu\s*cầu|đáp\s*ứng|thông\s*tin|c[ấầ]u\s*hình|thông\s*số|tiêu\s*chí"
                     r"|chỉ\s*tiêu|chi\s*tiết|tính\s*năng|đặc\s*tính|điều\s*kiện|bảo\s*hành|kỹ\s*thuật)(?![^\W\d_])")
CONFIG = re.compile(r"(?i)c[ấầ]u\s*hình|phạm\s*vi\s*cung\s*cấp|danh\s*mục\s*(?:hàng\s*hóa\s*)?cung\s*cấp")
NOT_CONFIG = re.compile(r"(?i)kỹ\s*thuật|thông\s*số|tính\s*năng|chỉ\s*tiêu|tiêu\s*chí")
ROMAN = re.compile(r"^\s*[IVX]{1,5}\.?\s*$")
PARA_STT = re.compile(r"(?i)^(?:danh\s+mục|mục|stt)\s*(?:số\s*)?(\d+)\s*[:.\-–]\s*")
MARK = re.compile(r"^\s*(?:(?P<dash>[-–—])(?=\s*[^\W\d_(])|(?P<plus>\+)|(?P<dot>[•●▪◦∙*])|(?P<num>\d{1,2}(?:\.\d{1,2})+)\.?(?=\s+[^\W\d_])"
                  r"|(?P<n1>\d{1,2})[.)](?=\s+[^\W\d_])|(?P<alpha>[a-zđ])\)|(?P<roman>[ivx]{1,4})\))\s*")


def nfc(text) -> str:
    return unicodedata.normalize("NFC", str(text or ""))


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


# ---------- reading the .docx ----------

def _first_run_props(p) -> tuple[bool, bool]:
    for r in p.iter(qn("w:r")):
        if not "".join(t.text or "" for t in r.iter(qn("w:t"))).strip():
            continue
        rpr = r.find(qn("w:rPr"))

        def on(tag):
            el = rpr.find(qn(tag)) if rpr is not None else None
            return el is not None and el.get(qn("w:val")) not in ("0", "false")
        return on("w:b"), on("w:i")
    return False, False


def _text_mark(text: str) -> tuple[str, str, str]:
    """(list marker kind, text without it, the marker) for markers typed into the text."""
    m = MARK.match(text)
    if not m:
        return "", text, ""
    kind, label = next((k, v) for k, v in m.groupdict().items() if v)
    if kind == "num":
        kind = f"n{label.count('.') + 1}"
    return kind, text[m.end():], label


def _stt_kind(stt: str) -> str:
    stt = stt.strip().rstrip(".)")
    if re.fullmatch(r"\d+", stt):
        return "n1"
    if re.fullmatch(r"\d+(?:\.\d+)+", stt):
        return f"n{stt.count('.') + 1}"
    if re.fullmatch(r"[a-zđ]", stt):
        return "alpha"
    return ""


class _Doc:
    """One document read into body blocks: ("p", seg) and ("t", [[cells per grid column] per row])."""

    def __init__(self, data: bytes):
        if data[:2] != b"PK":
            data = doc_to_docx(data)
        doc = Document(BytesIO(data))
        self.numbering = _numbering(doc)
        self.style_props = _style_props(doc)
        self.counters: dict[str, list[int]] = {}
        self.blocks = []
        for block in doc.element.body.iterchildren():
            if block.tag == qn("w:p"):
                self.blocks += [("p", s) for s in self.para(block)]
            elif block.tag == qn("w:tbl"):
                self.blocks.append(("t", [self.row(tr) for tr in block.findall(qn("w:tr"))]))

    def para(self, p) -> list[dict]:
        """A paragraph as its line-break separated segments {text, bold, italic, kind}; the list marker (typed or
        Word numbering) is removed from the text and kept as `kind` on the first segment."""
        parts = [""]
        for r in p.iter(qn("w:r")):
            for child in r:
                if child.tag == qn("w:t"):
                    parts[-1] += child.text or ""
                elif child.tag in (qn("w:tab"), qn("w:ptab")):
                    parts[-1] += " "
                elif child.tag == qn("w:cr") or (child.tag == qn("w:br") and child.get(qn("w:type")) in (None, "textWrapping")):
                    parts.append("")
                elif child.tag == qn("w:noBreakHyphen"):
                    parts[-1] += "-"
        parts = [_squash(nfc(t)) for t in parts]
        if not any(parts):
            return []
        bold, italic = _first_run_props(p)
        kind = ""
        ppr = p.find(qn("w:pPr"))
        style = ppr.find(qn("w:pStyle")) if ppr is not None else None
        own = _ppr_props(ppr)
        inherited = self.style_props(style.get(qn("w:val"))) if style is not None else (None, None, None)
        num_id = own[0] if own[0] is not None else inherited[0]
        levels = self.numbering.get(num_id) if num_id not in (None, "0") else None
        if levels:
            ilvl = min(8, own[1] if own[1] is not None else (inherited[1] or 0))
            count = self.counters.setdefault(num_id, [0] * 9)
            count[ilvl] += 1
            count[ilvl + 1:] = [0] * (8 - ilvl)
            label, bullet = _list_label(levels, count, ilvl)
            numbered = _stt_kind(label) or "w"
            kind = (f"b{ilvl}" if bullet and levels.get(ilvl, ("",))[0] != "none" else "" if bullet
                    else numbered if ilvl == 0 else f"{numbered}@{ilvl}")
        out = []
        for text in parts:
            if not text:
                continue
            typed, text, label = _text_mark(text)
            out.append({"text": text, "bold": bold, "italic": italic, "kind": (kind if not out else "") or typed, "label": label})
        return out

    def cell(self, tc) -> list[dict]:
        segs = []
        for child in tc:
            if child.tag == qn("w:p"):
                segs += self.para(child)
            elif child.tag == qn("w:tbl"):
                segs += [s for p in child.iter(qn("w:p")) for s in self.para(p)]
        return segs

    def row(self, tr) -> list[Optional[list]]:
        """Cells on the table grid: a cell's segments in its first grid column, None in the other columns it spans;
        vertically merged continuation cells are empty."""
        out: list[Optional[list]] = []
        trpr = tr.find(qn("w:trPr"))
        before = trpr.find(qn("w:gridBefore")) if trpr is not None else None
        if before is not None:
            out += [[] for _ in range(int(before.get(qn("w:val")) or 0))]
        for tc in tr.findall(qn("w:tc")):
            tcpr = tc.find(qn("w:tcPr"))
            span, cont = 1, False
            if tcpr is not None:
                gs = tcpr.find(qn("w:gridSpan"))
                span = max(1, int(gs.get(qn("w:val")) or 1)) if gs is not None else 1
                vm = tcpr.find(qn("w:vMerge"))
                cont = vm is not None and vm.get(qn("w:val")) in (None, "continue")
            out += [[] if cont else self.cell(tc)] + [None] * (span - 1)
        return out


