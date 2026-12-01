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


def _text(cell) -> str:
    return " ".join(s["text"] for s in cell or [])


def _labels(row) -> list[str]:
    """Header text per grid column (a spanning cell repeats its text)."""
    out, last = [], ""
    for cell in row:
        last = last if cell is None else _text(cell)
        out.append(last)
    return out


def _columns(labels: list[str]) -> Optional[dict]:
    """Column roles from a header row, or None when it is not the header of a configuration table."""
    low = [_squash(h.lower()) for h in labels]
    stt_cols = [i for i, h in enumerate(low) if re.fullmatch(r"\W*(?:stt|tt|số\s*tt|số\s*thứ\s*tự)(?:\W*(?:hsmt|hsdt|hđ|hợp\s*đồng|theo\s*\S+))?\W*", h)]
    # "TT HSMT" / "contract item number" (the tender's numbering) wins over a table's own running "TT"
    stt = next((i for i in stt_cols if re.search(r"hsmt|hsdt|hđ|hợp\s*đồng|theo", low[i])), stt_cols[0] if stt_cols else None)
    aside = r"tham\s*chiếu|tài\s*liệu|ghi\s*chú|chứng\s*minh|seri|serial|\bsn\b|số\s*lô|\blot\b"
    text_cols = [i for i, h in enumerate(low) if h and i != stt and not re.search(aside, h)
                 and not re.fullmatch(r"\W*(?:số\s*lượng|sl|đvt|đơn\s*vị(?:\s*tính)?)\W*", h)]
    offer = next((i for i in text_cols if re.search(r"hsdt|đáp\s*ứng|chào|đề\s*xuất|thực\s*tế|nhà\s*thầu", low[i])), None)
    request = [i for i in text_cols if re.search(r"yêu\s*cầu|hsmt", low[i]) and i != offer]
    if offer is None:
        tender = [i for i in text_cols if re.search(r"hsmt|hsdt", low[i])]
        plain = [i for i in tender if not re.search(r"yêu\s*cầu", low[i])]
        if len(tender) >= 2 and plain:
            offer = plain[-1]
        elif len(text_cols) == 1 and re.search(r"c[ấầ]u\s*hình|nội\s*dung|đáp\s*ứng", low[text_cols[0]]):
            offer = text_cols[0]
        else:
            named = [i for i in text_cols if re.search(r"tên\s*(?:thiết\s*bị|hàng|máy|sản\s*phẩm|vật\s*tư)|danh\s*mục|mô\s*tả|c[ấầ]u\s*hình", low[i])]
            offer = named[0] if len(named) == 1 else None
    if stt is None or offer is None:
        return None
    find = lambda pattern: next((i for i, h in enumerate(low) if re.fullmatch(pattern, h)), None)
    return {"n": len(labels), "stt": stt, "offer": offer, "req": next((i for i in request if i != offer), None),
            "qty": find(r"\W*(?:số\s*lượng|sl)(?:\s*\(.*\))?\W*"), "unit": find(r"\W*(?:đvt|đơn\s*vị(?:\s*tính)?)\W*"),
            "note": find(r"\W*ghi\s*chú\W*")}


def _rows(doc: _Doc) -> tuple[list[dict], dict[str, set]]:
    """Rows of the configuration tables in reading order {stt, offer, req, qty, unit, table, row}, and the summary-table
    names per STT (to find the STT of a machine row that has none). Without such a table, body paragraphs are rows."""
    rows, names = [], {}
    cols, t_index = None, -1
    for kind, block in doc.blocks:
        if kind != "t":
            continue
        t_index += 1
        header = None
        for i, r in enumerate(block[:3]):
            found = _columns(_labels(r))
            if not found and i + 1 < len(block) and len(block[i + 1]) == len(r):
                # a two-row header ("Contents" spanning "E-HSMT requirement" | "E-HSDT offer"): read both rows per column
                found = _columns([f"{a} {b}".strip() for a, b in zip(_labels(r), _labels(block[i + 1]))])
                i = i + 1 if found else i
            if found:
                cols, header = found, i
                break
        if header is None and not (cols and len(block[0]) == cols["n"]):
            cols = None
        for i, r in enumerate(block):
            first = _text(r[0]).strip() if r else ""
            if re.fullmatch(r"\d+", first):
                names.setdefault(first, set()).update(_key(c[0]["text"]) for c in r[1:] if c)
            if cols is None or (header is not None and i <= header) or len(r) < cols["n"]:
                continue
            get = lambda k: (r[cols[k]] or []) if cols.get(k) is not None else []
            if re.fullmatch(r"\(\d+\)", _text(get("stt")).strip()):
                continue
            rows.append({"stt": _text(get("stt")).strip(), "offer": get("offer"), "req": get("req"), "qty": _text(get("qty")).strip(),
                         "note": get("note"),
                         "unit": _text(get("unit")).strip(), "table": t_index, "row": i})
    if not rows:
        for k, (kind, seg) in enumerate(doc.blocks):
            if kind != "p":
                continue
            last = rows[-1] if rows else None
            if last and last["offer"][0]["bold"] and (HEADER_ATTR.match(seg["text"]) or MACHINE_QTY.match(seg["text"])):
                last["offer"].append(seg)
                continue
            m = PARA_STT.match(seg["text"])
            stt = (m.group(1) if m else "") or (seg["label"] if seg["kind"] == "n1" else "")
            if m:
                seg = {**seg, "text": seg["text"][m.end():]}
            rows.append({"stt": stt, "offer": [seg], "req": [], "qty": "", "unit": "", "table": -1, "row": k, "para": True})
    return rows, names


def _key(text: str) -> str:
    return re.sub(r"[^0-9a-zà-ỹđ]", "", nfc(text).lower())


# ---------- lines ----------

def _qty_tuple(num: str, unit: str) -> tuple[float, str, str]:
    """(count, unit exactly as written – "roll / pack", "Unit" –, as written)."""
    unit = _squash(unit or "")
    return float(num.replace(",", ".")), unit, f"{num} {unit}".strip()


def _lower_first(text: str) -> str:
    """The first word in lower case unless it is an acronym ("Integrated" -> "integrated", "USB" stays)."""
    m = re.search(r"[^\W\d_]", text)
    if m and text[m.start()].isupper() and text[m.start() + 1:m.start() + 2].islower():
        return text[:m.start()] + text[m.start()].lower() + text[m.start() + 1:]
    return text


def _note(text: str) -> str:
    """A note as printed: the source's own words and brackets; a provenance note ("Integrated into the main unit",
    "Purchased in Vietnam", "Included items …") is not capitalised."""
    text = text.strip()
    inner = re.sub(r"^[\s(\[–—-]+", "", text)
    return _lower_first(text) if PROVENANCE.match(inner) else text


def _inline_notes(text: str) -> str:
    """Provenance notes in brackets inside an item name are not capitalised: "Printer (Purchased in Vietnam)"."""
    return re.sub(r"[(\[][^()\[\]]+[)\]]", lambda m: _note(m.group(0)), text)


def _lead_note(rest: str) -> str:
    """Text after the quantity: a leading bracket group becomes a note, plain words are bracketed."""
    if rest[:1] in "([":
        close = {"(": ")", "[": "]"}[rest[0]]
        depth, end = 0, len(rest)
        for k, ch in enumerate(rest):
            depth += ch == rest[0]
            depth -= ch == close
            if depth == 0:
                end = k + 1
                break
        return _note(rest[:end]) + rest[end:]
    return rest if rest.endswith(":") else _note(rest)


def split_qty(text: str) -> tuple[str, Optional[tuple[float, str, str]]]:
    """(name as printed, quantity) of an item line: "Power cable: 01 unit (Integrated into the main unit)" ->
    ("Power cable (integrated into the main unit)", (1, "unit", "01 unit")). A count after a dash ("… - 01 set, delivered …")
    is read but the sentence is kept whole."""
    m = QTY.search(text)
    if m:
        name, rest = text[:m.start()].rstrip(), text[m.end():].strip()
        if rest[:1] in ",;.":
            name += rest
        elif rest:
            name += " " + _lead_note(rest)
        return name, _qty_tuple(m.group(1), m.group(2))
    m = DASH_QTY.search(text)
    if m:
        return text, _qty_tuple(m.group(1), m.group(2))
    m = TAIL_QTY.search(text)
    if m:
        return text[:m.start()].rstrip(), _qty_tuple(m.group(1), m.group(2))
    return text, None


def _fmt(n: float) -> str:
    return f"{int(n):02d}" if float(n).is_integer() else f"{n:g}".replace(".", ",")


def _is_heading(row: dict) -> Optional[str]:
    """"config" / "other" when the row is a section heading, else None."""
    cells = [row["offer"], row["req"]]
    text = next((_text(c) for c in cells if c), "")
    roman = bool(ROMAN.match(row["stt"]))
    segs = row["offer"] or row["req"]
    if not text or (not roman and len(segs) != 1):
        return None
    head = segs[0]["text"]
    if len(head) > 80 or QTY.search(head) or MACHINE_QTY.match(head):
        return None
    if not (roman or HEADING.match(head)):
        return None
    return "config" if CONFIG.search(head) and not NOT_CONFIG.search(head) else "other"


def _heading_seg(text: str) -> Optional[str]:
    """A section heading written as a line inside a cell ("SUPPLIED CONFIGURATION:", "SPECIFICATIONS:")."""
    if len(text) > 60 or QTY.search(text) or MACHINE_QTY.match(text) or not HEADING.match(text):
        return None
    letters = re.sub(r"[^\w]", "", text)
    if not (text.rstrip().endswith(":") or (letters.isupper() and len(letters) > 3)):
        return None
    return "config" if CONFIG.search(text) and not NOT_CONFIG.search(text) else "other"


def _chunks(segs: list[dict]) -> list[tuple[Optional[str], list[dict]]]:
    """A cell split at the section headings written inside it: [(heading kind or None, segments)]."""
    out: list = [(None, [])]
    for k, seg in enumerate(segs):
        head = _heading_seg(seg["text"]) if k > 0 or len(segs) > 1 else None
        if head:
            out.append((head, []))
        else:
            out[-1][1].append(seg)
    return [c for c in out if c[0] or c[1]]


def _machine_header(row: dict, current: Optional[dict], section: Optional[str]) -> bool:
    segs = row["offer"]
    if segs and HEADING.match(segs[0]["text"]) and len(segs[0]["text"]) <= 60 and not HEADER_ATTR.match(segs[0]["text"]):
        segs = segs[1:]
    if not segs or QTY.search(segs[0]["text"]) or HEADER_ATTR.match(segs[0]["text"]):
        return False
    attrs = sum(1 for s in segs if HEADER_ATTR.match(s["text"]))
    # a count in the quantity column alone marks a machine only on a numbered row (items of a list have no STT)
    counted = any(MACHINE_QTY.match(s["text"]) for s in segs[1:]) or (bool(_column_qty(row)) and bool(re.match(r"\s*\d+", row["stt"])))
    if counted and attrs >= 1:
        return True
    return attrs >= 2 and section != "config" and (bool(re.fullmatch(r"\d+", row["stt"])) or current is None)


def _plain_header(rows: list[dict], index: int) -> bool:
    """A set may have no model or maker of its own: only its components do."""
    row = rows[index]
    segs = row["offer"]
    if not segs or not re.fullmatch(r"\d+", row["stt"]):
        return False
    title = segs[0]["text"]
    if (not any(c.isalpha() for c in title) or HEADING.match(title) or ATTR.match(title)
            or MACHINE_QTY.match(title) or QTY.search(title) or MAIN_BODY.match(title)):
        return False
    inline = any(MACHINE_QTY.match(s["text"]) for s in segs[1:])
    if not inline:
        # A separate quantity column is also common on accessory rows. Bold is
        # only supporting evidence here, interchangeable with matching titles.
        same_name = row["req"] and _key(row["req"][0]["text"]) == _key(title)
        if not _column_qty(row) or not (same_name or segs[0]["bold"]):
            return False
    # General requirements can intervene. Never borrow the next item's
    # configuration, even if the current title is bold.
    for i in range(index + 1, len(rows)):
        following = rows[i]
        if following["table"] != row["table"] or re.fullmatch(r"\d+", following["stt"]):
            break
        if _is_heading(following) == "config":
            return True
        if _machine_header(following, row, None):
            break
    return False


# ---------- items and levels ----------

def _cell_items(segs: list[dict], row: dict, cell_id: int, src: dict, items: list, orphans: list) -> None:
    """Split one bidder cell into items {text, qty, lines, kind, intro, cell, first} appended to `items`."""
    in_list = False
    current = items[-1] if items else None
    for k, seg in enumerate(segs):
        text = seg["text"]
        where = {**src, "para": k, "text": text}
        if ATTR.match(text):
            if current is None:
                orphans.append(where)
            else:
                current["lines"].append(text)
            continue
        if NOTE.match(text):
            if current is None:
                orphans.append(where)
            else:
                current["lines"].append(_note(text))
            continue
        first = k == 0
        kind = (row["kind"] if first else "") or seg["kind"]
        if not first and not kind and not in_list and current is not None and current["cell"] == cell_id:
            kind = current["kind"]
        name, qty = split_qty(text)
        name = _inline_notes(name)
        if not (first or seg["kind"] or qty or in_list or current is None):
            current["lines"].append(text)
            continue
        if qty is None and first and row.get("qty"):
            m = CELL_QTY.match(row["qty"])
            if m:
                qty = _qty_tuple(m.group(1), m.group(2) or row.get("unit") or "")
        intro = bool(INTRO.search(name))
        current = {"text": name, "qty": qty, "lines": [], "kind": kind or "none", "intro": intro, "cell": cell_id, "first": first,
                   "noted": name.endswith(")"), "source": where, "each": bool(EACH.search(name)), "children": []}
        items.append(current)
        in_list = in_list or intro


def _nest(items: list[dict], warnings: list[str]) -> list[dict]:
    """Items -> tree by intro lines and list markers (see the module docstring). When the rows after an intro are marked
    like the intro itself, its group is taken to run up to the next such intro (flagged in `warnings`)."""
    roots: list[dict] = []
    # a level: its items, their marker kind (None until the first one), the item that opened it, whether its items
    # are lines of the opener's own cell (the level then ends with that cell)
    stack = [{"children": roots, "kind": None, "parent": None, "incell": False}]
    prev = None
    for item in items:
        k = item["kind"]
        if item["first"]:
            while len(stack) > 1 and stack[-1]["incell"]:
                stack.pop()
        while True:
            top = stack[-1]
            parent = top["parent"]
            same_cell = parent is not None and not item["first"] and item["cell"] == parent["cell"]
            if top["kind"] is None:
                if parent is not None and k == parent["kind"] and not same_cell:
                    if item["intro"]:
                        stack.pop()
                        continue
                    top["guessed"] = True
                    warnings.append(f"\"{parent['text']}\": các mục con đánh dấu giống nó, tạm coi là đến mục \"… gồm:\" kế tiếp")
                top["kind"], top["incell"] = k, same_cell
            elif top.get("guessed") and item["intro"] and k == top["kind"]:
                stack.pop()
                continue
            elif k != top["kind"]:
                if any(f["kind"] == k for f in stack[:-1]):
                    stack.pop()
                    continue
                stack.append({"children": prev["children"], "kind": k, "parent": prev,
                              "incell": not item["first"] and item["cell"] == prev["cell"]})
            break
        stack[-1]["children"].append(item)
        if item["intro"]:
            stack.append({"children": item["children"], "kind": None, "parent": item, "incell": False})
        prev = item
    return roots


def _node(item: dict, level: int, path: str, machines: Optional[float], factor: float, warnings: list[str]) -> Node:
    qty: Qty
    if item["qty"]:
        n, unit, raw = item["qty"]
        total = n * factor * (machines or 1)
        qty = {"n": total, "unit": unit, "raw": f"{_fmt(total)} {unit}".strip(), "per_machine": raw}
    else:
        qty = {"n": None, "unit": "", "raw": "", "per_machine": ""}
        warnings.append(f"\"{item['text']}\": không ghi số lượng – cần điền")
    node: Node = {"id": path, "text": item["text"], "lines": item["lines"], "qty": qty, "level": level, "intro": item["intro"],
                  "children": [], "label": {}, "source": item["source"]}
    # "each … includes:" groups: children are multiplied by the machine count only, never by the group's own count
    inner = factor
    if item["each"] and item["qty"]:
        warnings.append(f"\"{item['text']}\": mục con ghi cho mỗi {item['qty'][1]} – đã nhân theo số máy chính, không nhân {_fmt(item['qty'][0])} {item['qty'][1]}, cần kiểm tra")
    node["children"] = [_node(c, level + 1, f"{path}/{i}", machines, inner, warnings) for i, c in enumerate(item["children"], start=1)]
    return node


def _renumber(nodes: list[Node], prefix: str) -> None:
    for i, node in enumerate(nodes, start=1):
        node["id"] = f"{prefix}/{i}"
        _renumber(node.get("children", []), node["id"])


# ---------- machines ----------

def _machine_qty(text: str) -> Optional[Qty]:
    m = MACHINE_QTY.match(text)
    if not m:
        return None
    n, unit = float(m.group(1).replace(",", ".")), m.group(2) or ""
    written = text[m.start(1):m.end(1)]
    lead = re.search(r"0*" + re.escape(written) + r"$", text[:m.end(1)])
    return {"n": n, "unit": unit, "raw": f"{lead.group(0) if lead else written} {unit}".strip(),
            "per_machine": _squash(text.split(":", 1)[-1])}


def _column_qty(row: dict) -> Optional[Qty]:
    """The machine count from separate "Quantity" / "Unit" columns of its header row."""
    m = CELL_QTY.match(row.get("qty") or "")
    if not m or not row.get("qty"):
        return None
    unit = _squash(m.group(2) or row.get("unit") or "")
    n = float(m.group(1).replace(",", "."))
    return {"n": n, "unit": unit, "raw": f"{m.group(1)} {unit}".strip(), "per_machine": f"{m.group(1)} {unit}".strip()}


def _header(row: dict) -> tuple[str, list[str], Qty]:
    segs = list(row["offer"])
    if segs and HEADING.match(segs[0]["text"]) and len(segs[0]["text"]) <= 60 and not HEADER_ATTR.match(segs[0]["text"]):
        segs = segs[1:]
    title, lines, qty = segs[0]["text"], [], {}
    for seg in segs[1:]:
        text = seg["text"]
        found = _machine_qty(text)
        if found:
            qty = found
        else:
            lines.append(text)
    return title, lines, qty or _column_qty(row) or {}


def _stt(row: dict, names: dict[str, set], filename: str) -> str:
    lead = re.match(r"\s*(\d+)(?:\s*\(.*\))?\s*$", row["stt"])
    if lead:
        return str(int(lead.group(1)))
    keys = {_key(s["text"]) for s in (row["req"][:1] + row["offer"][:1])} - {""}
    found = [stt for stt, ns in names.items() if keys & ns]
    if len(found) == 1:
        return str(int(found[0]))
    m = re.match(r"\D{0,8}?(\d+)", filename.rsplit("/", 1)[-1])
    return str(int(m.group(1))) if m else ""


def _read(filename: str, data: bytes) -> tuple[list[dict], list[Source], list[str]]:
    """Raw machines of one file: {stt, title, lines, qty, items, source}."""
    doc = _Doc(data)
    rows, names = _rows(doc)
    machines, unplaced, warnings = [], [], []
    current, section, intro_seen = None, None, False
    for cell_id, row in enumerate(rows):
        row["kind"] = _stt_kind(row["stt"])
        src: Source = {"file": filename, "table": row["table"], "row": row["row"]}
        if _machine_header(row, current, section) or _plain_header(rows, cell_id):
            title, lines, qty = _header(row)
            current = {"stt": _stt(row, names, filename), "title": title, "lines": lines, "qty": qty, "items": [], "config": False,
                       "source": {**src, "text": _text(row["offer"])}}
            machines.append(current)
            section, intro_seen = None, False
            continue
        if current is None:
            continue
        heading = _is_heading(row)
        if heading:
            section = heading
            current["config"] = current["config"] or heading == "config"
            continue
        note = _text(row.get("note")).strip()
        for head, segs in _chunks(row["offer"]):
            if head:
                section = head
                current["config"] = current["config"] or head == "config"
                row = {**row, "kind": ""}
            if section != "config":
                if len(segs) == 1 and not current["qty"]:
                    current["qty"] = _machine_qty(segs[0]["text"]) or {}
                continue
            if not current["items"] and segs and BARE_INTRO.match(segs[0]["text"]):
                segs = segs[1:]
                intro_seen = True
            if not segs:
                continue
            if not intro_seen:
                intro_seen = True
                restates = _key(segs[0]["text"]).startswith(_key(current["title"])) and len(_key(current["title"])) >= 12
                if (restates or INTRO.search(segs[0]["text"]) and not split_qty(segs[0]["text"])[1]) and not row["kind"]:
                    segs = segs[1:]
                    if not segs:
                        continue
                    row = {**row, "kind": ""}
            before = len(current["items"])
            _cell_items(segs, row, cell_id, src, current["items"], unplaced)
            if note and len(current["items"]) > before:
                current["items"][before]["lines"].append(note)
                note = ""
    # the same STT listed twice in one file (a summary table before the configuration tables): keep the one with content
    keep = []
    for m in machines:
        twin = next((k for k in keep if k["stt"] and k["stt"] == m["stt"]), None)
        if twin is None:
            keep.append(m)
        elif (m["config"] or m["items"]) and not (twin["config"] or twin["items"]):
            keep[keep.index(twin)] = m
        elif (m["config"] or m["items"]) and (twin["config"] or twin["items"]):
            keep.append(m)
    machines = keep
    for m in machines:
        if not m["config"]:
            warnings.append(f"{filename}: STT {m['stt']} – không thấy phần cấu hình")
    return machines, unplaced, warnings


def _machine(raw: dict, warnings: list[str]) -> Machine:
    mid = f"m{raw['stt']}" if raw["stt"] else f"m-{_key(raw['title'])[:16]}"
    count = raw["qty"].get("n")
    if count is None:
        warnings.append(f"STT {raw['stt']}: không thấy số lượng máy")
    tree = _nest(raw["items"], warnings)
    children = [_node(item, 1, "", count, 1, warnings) for item in tree]
    main = _main_body(children, raw["title"])
    if main is not None:
        children.remove(main)
        children.insert(0, main)
        main["main"] = True
        if not main["qty"].get("raw") and raw["qty"]:
            main["qty"] = {**raw["qty"], "raw": f"{_fmt(count)} {raw['qty']['unit']}".strip()} if count is not None else dict(raw["qty"])
            warnings[:] = [w for w in warnings if not w.startswith(f"\"{main['text']}\": không ghi số lượng")]
    elif not any(MAIN_BODY.match(n["text"]) for n in _walk(children)):
        children.insert(0, {"text": "Máy chính", "main": True, "lines": [], "level": 1, "intro": False, "children": [], "label": {},
                            "source": raw["source"], "qty": {**raw["qty"], "raw": f"{_fmt(count)} {raw['qty']['unit']}".strip()}
                            if raw["qty"] and count is not None else
                            {"n": None, "unit": "", "raw": "", "per_machine": ""}})
    _renumber(children, mid)
    return {"id": mid, "stt": raw["stt"], "title": raw["title"], "lines": raw["lines"], "qty": raw["qty"], "intro": MAIN_INTRO,
            "children": children, "label": {}, "source": raw["source"]}


BODY = re.compile(r"(?i)^\W*(?:(?:thân|khối)\s+(?:máy|tủ|nồi|đèn|bàn|ghế)|(?:máy|tủ|đèn|nồi|thiết\s*bị|bộ\s*máy)\s+chính)(?![^\W\d_])")
GENERIC = {"máy", "hệ", "thống", "thiết", "bị", "bộ", "các", "loại", "và", "có", "kèm", "với", "cho", "dùng", "tự", "động", "theo", "dõi"}


def _words(text: str) -> set:
    return {w for w in re.findall(r"[^\W_]+", nfc(text).lower().split("(")[0] + " " + nfc(text).lower()) if len(w) > 1} - GENERIC


def _walk(nodes):
    for n in nodes:
        yield n
        yield from _walk(n.get("children", []))


def _main_body(children: list, title: str):
    """The source line describing the machine body itself – it is printed verbatim as the "Main unit" row: a level-1
    "Main unit …" / "Main body …" / "Main cabinet …" line, or a first line naming the machine itself (not a group "… includes:")."""
    found = next((c for c in children if BODY.match(c["text"]) or MAIN_BODY.match(c["text"])), None)
    if found is not None:
        return found
    first = children[0] if children else None
    if first is None:
        return None
    head = first["text"].split("(")[0]
    # a group ("…, includes:") names the body only when it is a "Device …" line ("Holter monitor (…), includes:")
    body = r"máy" if first["intro"] or first["children"] else r"máy|hệ\s*thống|thiết\s*bị"
    if re.match(rf"(?i)^\W*(?:{body})\b", head) and _words(head) & _words(title):
        return first
    return None


def _sort_key(stt: str):
    return (0, int(stt)) if stt.isdigit() else (1, stt)


def _expand(files: list[tuple[str, bytes]], warnings: list[str]) -> list[tuple[str, bytes]]:
    """Word files inside .zip uploads are read as if uploaded one by one (in name order); other members are skipped."""
    out = []
    for name, data in files:
        if data[:2] == b"PK" and not name.lower().endswith((".docx", ".docm", ".dotx")):
            try:
                with zipfile.ZipFile(BytesIO(data)) as z:
                    if "[Content_Types].xml" not in z.namelist():
                        members = sorted(n for n in z.namelist() if n.lower().endswith((".docx", ".doc")) and not n.split("/")[-1].startswith(("~$", "._")))
                        if not members:
                            warnings.append(f"{name}: không có file Word nào trong file nén")
                        out += [(f"{name}/{n}", z.read(n)) for n in members]
                        continue
            except zipfile.BadZipFile:
                pass
        out.append((name, data))
    return out


def _safe_read(name: str, data: bytes, warnings: list[str]) -> tuple[list[dict], list[Source], list[str]]:
    try:
        raws, lost, notes = _read(name, data)
    except Exception as exc:
        warnings.append(f"{name}: không đọc được file ({'file .doc cần LibreOffice' if data[:2] != b'PK' else type(exc).__name__}) – hãy lưu lại dạng .docx")
        return [], [], []
    if not raws:
        notes = notes + [f"{name}: không tìm thấy máy nào trong file – kiểm tra lại bố cục"]
    return raws, lost, notes


def machines_in(files: list[tuple[str, bytes]]) -> list[dict]:
    """Main machines found in the files, sorted by STT: [{stt, title, file}]."""
    out, ignored = [], []
    for name, data in _expand(files, ignored):
        out += [{"stt": m["stt"], "title": m["title"], "file": name} for m in _safe_read(name, data, ignored)[0]]
    return sorted(out, key=lambda m: _sort_key(m["stt"]))


def parse(files: list[tuple[str, bytes]], stts: Optional[list[str]] = None) -> CertDraft:
    """Configuration files -> CertDraft with the chosen machines (all when `stts` is None), sorted by STT."""
    wanted = None if stts is None else {str(s).strip().lstrip("0") or "0" for s in stts}
    machines, unplaced, warnings, used = [], [], [], []
    for name, data in _expand(files, warnings):
        raws, lost, notes = _safe_read(name, data, warnings)
        picked = [m for m in raws if wanted is None or (m["stt"].lstrip("0") or "0") in wanted]
        if picked or wanted is None:
            used.append(name)
            unplaced += lost
            warnings += notes
        machines += [_machine(m, warnings) for m in picked]
    seen = {}
    for m in machines:
        if m["stt"] in seen:
            warnings.append(f"STT {m['stt']} có trong hai file: {seen[m['stt']]} và {m['source'].get('file')}")
        seen[m["stt"]] = m["source"].get("file")
    machines.sort(key=lambda m: _sort_key(m["stt"]))
    return {"machines": machines, "unplaced": unplaced, "warnings": warnings, "files": used}
