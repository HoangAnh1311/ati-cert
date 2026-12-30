"""Certificate writer: CertDraft -> the Word certificate template (and the same result table as HTML); a finished certificate -> CertDraft.

Result table, the inspector's layout: STT | [contract item number] | Item name and type | Quantity.
  machine row: STT (and contract item number), bold title, the header lines verbatim, italic closing line (Machine.intro), qty;
  child rows:  the main-body row first (the source's own line, or a plain "Main unit" for a machine without children), then
               the supplied rows. The STT (and contract item number) cells of all child rows of a machine are
               ONE vertically merged cell (only those columns). Level-1 rows have no bullet, level 2+ start with "- "
               (level 3+ indented by INDENT per level); a row with children ends with an italic intro wording.
  With a contract item number column the STT column numbers the machines 1, 2, … and contract item number holds Machine.stt_hd (or stt).
  Quantities are Qty.raw verbatim; a row without one stays empty and is highlighted (warnings() lists it).
Label values (LabelFields) become lines of their row: Model, grouped REF/LOT/SN identifiers from the observed labels,
then "Year of manufacture" (only when the label has a year) after the
manufacturing lines (Manufacturer / Country of manufacture / Origin), else after SN. A Model line already in the row takes the label's
model; a REF on a label without model replaces the row's Model/Product code line unless the row has a separate REF.
A flagged value is printed highlighted (docx) / with class "flagged" (HTML).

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

from . import cert_import, config, docgen, draft_export, fill
from .certdraft import CertDraft, LabelFields, Machine, Node, Qty

TEMPLATE_PATH = Path(os.getenv("GSKT_CERT_TEMPLATE", str(config.API_DIR / "templates" / "configuration.docx")))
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


def _paired_codes(line: str) -> List[str]:
    """Separate a paired heading before merging a partial photo read. Ordinary model slashes stay intact."""
    key, value = _split_kv(line)
    if value and "/" in value and re.fullmatch(r"(ky ma hieu|model) ?/ ?(ma san pham|ref)( (may|thiet bi) chinh)?", fold(key)):
        model, ref = (part.strip() for part in value.rsplit("/", 1))
        if model and ref:
            return [f"{key.split('/')[0].strip()}: {model}", f"REF: {ref}"]
    return [line]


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

    def flag(field, value, source=False):
        if not flags:
            return None
        found = hits(field, value) if source or anywhere else flags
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
    appendix = label.get("sn") == [docgen.PHU_LUC_NOTE]
    identifiers = fill.identifier_lines({**label, "sn": []} if appendix else label)
    codes = [(key, _values(value)) for key, value in identifiers]
    if appendix:
        codes.append(("SN", [docgen.PHU_LUC_NOTE]))
    if label.get("pairs"):
        # Older drafts only stored the first REF at the top level.
        totals = {key: docgen._uniq(v for k, values in codes if k == key for v in values) for key in ("REF", "LOT", "SN")}
        label = {**label, "ref": "; ".join(totals["REF"]), "lot": totals["LOT"], "sn": totals["SN"]}
    flag = _flagger(label)
    model, refs = (label.get("model") or "").strip(), _values(label.get("ref") or "")
    if model or refs or label.get("flags"):
        lines = [part for line in lines for part in _paired_codes(line)]
    out = [[(line, "", None)] for line in lines]
    model_at = ref_at = None
    printed_refs = {v.casefold() for v in refs}
    for i, line in enumerate(lines):
        match = _KV.match(line)
        if not match:
            continue
        key, value = match.groups()
        field = label_field(key)
        if field == "model" and model_at is None:
            model_at = i
        if field == "ref" and (value or refs):
            if ref_at is None:
                ref_at = i
            # Let the label block print matching REFs once, with their flags and paired LOT/SN.
            original = _values(value)
            remaining = [v for v in original if v.casefold() not in printed_refs]
            if refs and not remaining:
                out[i] = None
            elif len(remaining) < len(original):
                out[i] = [(f"{key}: {'; '.join(remaining)}", "", None)]
        if field in ("model", "ref") and value and not label.get(field) and label.get("flags"):
            # An uncertain photo may have a warning but no accepted value. Mark the source code in that case.
            warning = flag(field, value, source=True)
            if warning:
                out[i] = [(line[:match.start(2)], "", None), (value, "label", warning)]
    block, at = [], None
    if model_at is not None and model:
        m = _KV.match(lines[model_at])
        out[model_at] = [(lines[model_at][:m.start(2)], "", None), (model, "label", flag("model", model))]
        at = model_at + 1
    elif model_at is not None and refs and ref_at is None:
        out[model_at] = None
        at = model_at
    elif model_at is not None:
        at = model_at + 1
    elif model:
        block.append(_value_line("Model", [model], "model", flag))
    block.extend(_value_line(key, values, key.lower(), flag) for key, values in codes)
    kinds = [info_kind(line) for line in lines]
    if ref_at is not None:
        if at is None and (model or refs):
            at = ref_at
        elif not refs:
            at = max(at or 0, ref_at + 1)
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


def _italic_tail(text: str) -> list:
    at = intro_tail(text)
    if at < 0:
        return [(text, "", None)]
    return [s for s in ((text[:at], "", None), (text[at:], "i", None)) if s[0]]


def node_lines(node: Node) -> List[list]:
    """First line ("- " from level 2), the label-filled lines, and the intro wording (italic) of a row with children."""
    level = node.get("level") or 1
    text = (BULLET if level >= 2 else "") + _nfc(node.get("text"))
    lines = [_nfc(line) for line in node.get("lines") or []]
    body = label_lines(lines, node.get("label") or {})
    tail = bool(lines) and intro_tail(lines[-1]) >= 0
    if tail:
        last = next(i for i in range(len(body) - 1, -1, -1) if body[i] == [(lines[-1], "", None)])
        body[last] = _italic_tail(lines[-1])
    rows = [_italic_tail(text)] + body
    if (node.get("intro") or node.get("children")) and intro_tail(text) < 0 and not tail:
        rows.append([(DEFAULT_INTRO, "i", None)])
    return rows


def machine_lines(m: Machine) -> List[list]:
    lines = [_nfc(line) for line in m.get("lines") or []]
    return ([[(_nfc(m.get("title")).strip(), "b", None)]] + label_lines(lines, m.get("label") or {})
            + [[(_nfc(m.get("intro") or DEFAULT_INTRO).strip(), "i", None)]])


def _walk(nodes: List[Node]):
    for n in nodes or []:
        yield n
        yield from _walk(n.get("children"))


def _children(m: Machine) -> List[Node]:
    """The machine's rows; the first one is its main-body row ("Main body", "Main unit …" verbatim from the source), so a
    plain "Main unit" row is added only for a machine without rows."""
    return list(m.get("children") or []) or [{"id": f"{m.get('id', '')}/1", "text": MAIN_ROW, "level": 1, "qty": dict(m.get("qty") or {})}]


def warnings(draft: CertDraft) -> List[str]:
    """Rows printed without a quantity (left empty and highlighted, never invented)."""
    out = []
    for m in draft.get("machines") or []:
        if not ((m.get("qty") or {}).get("raw") or "").strip():
            out.append(f"Máy STT {m.get('stt', '')} “{m.get('title', '')}”: không có số lượng.")
        for n in _walk(_children(m)):
            if not ((n.get("qty") or {}).get("raw") or "").strip():
                out.append(f"Máy STT {m.get('stt', '')}, dòng “{n.get('text', '')}”: không có số lượng.")
    return out


QTY = re.compile(r"(\d+)\s*([^\d\s].*)?")


def _printed_qty(raw: str) -> str:
    """A quantity as certificates write it, "1 Set" -> "01 set": two digits, unit not capitalised, the unit word kept."""
    m = QTY.fullmatch((raw or "").strip())
    if not m:
        return raw or ""
    unit = m.group(2) or ""
    if unit[:1].isupper() and unit[1:2].islower():
        unit = unit[0].lower() + unit[1:]
    return f"{int(m.group(1)):02d} {unit}".strip()


def _appendix_code(label, main, pairs, sns):
    """Keep one table per row, naming each known group by its numbered serial slots."""
    if len(pairs) > 1:
        positions = {sn: i for i, sn in enumerate(sns, 1)}
        ranges = []
        for pair in pairs:
            codes = ", ".join(f"{k}: {v}" for k, v in fill.identifier_lines({**pair, "sn": []}))
            if not codes:
                continue
            # The same serial can belong to several components but has just one slot.
            runs = []
            for index in sorted(positions[s] for s in docgen._uniq(pair.get("sn") or [])):
                if runs and index == runs[-1][1] + 1:
                    runs[-1][1] = index
                else:
                    runs.append([index, index])
            ranges.extend(f"STT {start}–{end} ({codes})" for start, end in runs)
        if ranges:
            return "; ".join(ranges)
    return docgen._code_line(label, main)


def layout(draft: CertDraft, hd: bool = False) -> dict:
    """{"hd": bool, "rows": [{"id", "kind", "stt", "hd", "merge", "span", "indent", "lines", "qty"}]}."""
    machines = list(draft.get("machines") or [])
    hd = hd or any((m.get("stt_hd") or "").strip() for m in machines)
    rows, appendix = [], []

    def for_print(part, title, main):
        label = part.get("label") or {}
        pairs = fill.identifier_pairs(label)
        sns = docgen._uniq(sn for pair in pairs for sn in pair.get("sn") or [])
        if not docgen.needs_appendix(sns):
            return part
        qty = _printed_qty((part.get("qty") or {}).get("raw", ""))
        caption = f"{title}: {qty}" if qty else title
        appendix.append(docgen._appendix_entry(caption, _appendix_code(label, main, pairs, sns), sns))
        stripped = [{**pair, "sn": []} for pair in pairs]
        return {**part, "label": {**label, "pairs": stripped, "sn": [docgen.PHU_LUC_NOTE]}}

    for index, m in enumerate(machines, start=1):
        stt = str(index) if hd else (m.get("stt") or "")
        m = for_print(m, f"{stt or index}. {m.get('title', '')}", True)
        rows.append({"id": m.get("id", ""), "kind": "machine", "stt": stt, "hd": m.get("stt_hd") or m.get("stt") or "",
                     "merge": None, "span": 1, "indent": 0, "lines": machine_lines(m), "qty": _printed_qty((m.get("qty") or {}).get("raw", ""))})
        kids = list(_walk(_children(m)))
        for i, n in enumerate(kids):
            n = for_print(n, f"{stt or index}.{i + 1} {n.get('text', '')}", False)
            level = n.get("level") or 1
            rows.append({"id": n.get("id", ""), "kind": "node", "level": level, "stt": "", "hd": "",
                         "merge": "restart" if i == 0 else "continue", "span": len(kids) if i == 0 else 0,
                         "indent": max(0, level - 2), "lines": node_lines(n), "qty": _printed_qty((n.get("qty") or {}).get("raw", ""))})
    return {"hd": hd, "rows": rows, "appendix": appendix}


# ---------- docx ----------

_RPR_ORDER = ["rStyle", "rFonts", "b", "bCs", "i", "iCs", "caps", "smallCaps", "strike", "dstrike", "outline", "shadow", "emboss",
              "imprint", "noProof", "snapToGrid", "vanish", "webHidden", "color", "spacing", "w", "kern", "position", "sz", "szCs",
              "highlight", "u", "effect", "bdr", "shd", "fitText", "vertAlign", "rtl", "cs", "em", "lang", "eastAsianLayout",
              "specVanish", "oMath"]
_PPR_ORDER = ["pStyle", "keepNext", "keepLines", "pageBreakBefore", "framePr", "widowControl", "numPr", "suppressLineNumbers",
              "pBdr", "shd", "tabs", "suppressAutoHyphens", "kinsoku", "wordWrap", "overflowPunct", "topLinePunct", "autoSpaceDE",
              "autoSpaceDN", "bidi", "adjustRightInd", "snapToGrid", "spacing", "ind", "contextualSpacing", "mirrorIndents",
              "suppressOverlap", "jc", "textDirection", "textAlignment", "textboxTightWrap", "outlineLvl", "divId", "cnfStyle",
              "rPr", "sectPr", "pPrChange"]
_TCPR_ORDER = ["cnfStyle", "tcW", "gridSpan", "hMerge", "vMerge", "tcBorders", "shd", "noWrap", "tcMar", "textDirection",
               "tcFitText", "vAlign", "hideMark", "headers", "cellIns", "cellDel", "cellMerge", "tcPrChange"]


def _put(parent, tag: str, order: List[str], attrs: Optional[dict] = None):
    """Set child w:<tag> of parent (replacing an existing one) at its schema position."""
    old = parent.find(qn(f"w:{tag}"))
    if old is not None:
        parent.remove(old)
    el = parent.makeelement(qn(f"w:{tag}"), {qn(f"w:{k}"): v for k, v in (attrs or {}).items()})
    rank = order.index(tag)
    for i, child in enumerate(parent):
        name = child.tag.split("}")[-1]
        if name in order and order.index(name) > rank:
            parent.insert(i, el)
            return el
    parent.append(el)
    return el


def _drop(parent, *tags):
    for tag in tags:
        for el in parent.findall(qn(f"w:{tag}")):
            parent.remove(el)


def _rpr_of(p):
    r = p.find(qn("w:r"))
    rpr = r.find(qn("w:rPr")) if r is not None else None
    if rpr is None:
        ppr = p.find(qn("w:pPr"))
        rpr = ppr.find(qn("w:rPr")) if ppr is not None else None
    if rpr is None:
        return p.makeelement(qn("w:rPr"), {})
    rpr = copy.deepcopy(rpr)
    rpr.tag = qn("w:rPr")
    _drop(rpr, "rStyle", "highlight", "shd", "u", "vanish")
    return rpr


def _ppr_of(p):
    ppr = p.find(qn("w:pPr"))
    ppr = copy.deepcopy(ppr) if ppr is not None else p.makeelement(qn("w:pPr"), {})
    _drop(ppr, "pStyle", "numPr", "ind", "pPrChange", "sectPr")
    return ppr


class _Proto:
    """Formatting of the template's first machine row, per column: cell properties, paragraph properties, run properties."""

    def __init__(self, tr, ncols):
        tcs = tr.findall(qn("w:tc"))[:ncols]
        tcs += [tcs[-1]] * (ncols - len(tcs))
        self.tcpr = []
        self.ppr, self.rpr, self.title_ppr, self.title_rpr = [], [], [], []
        for tc in tcs:
            tcpr = tc.find(qn("w:tcPr"))
            tcpr = copy.deepcopy(tcpr) if tcpr is not None else tc.makeelement(qn("w:tcPr"), {})
            _drop(tcpr, "vMerge", "gridSpan", "hMerge", "cnfStyle", "tcPrChange")
            self.tcpr.append(tcpr)
            ps = tc.findall(qn("w:p")) or [tc.makeelement(qn("w:p"), {})]
            body = ps[1] if len(ps) > 1 else ps[0]
            self.title_ppr.append(_ppr_of(ps[0]))
            self.title_rpr.append(_rpr_of(ps[0]))
            self.ppr.append(_ppr_of(body))
            rpr = _rpr_of(body)
            if len(ps) == 1:
                _drop(rpr, "b")
            self.rpr.append(rpr)


def _run(rpr_proto, text: str, style: str, flagged: bool):
    rpr = copy.deepcopy(rpr_proto)
    _drop(rpr, "i", "iCs")
    if style == "b":
        _put(rpr, "b", _RPR_ORDER)
        _put(rpr, "bCs", _RPR_ORDER)
    else:
        _drop(rpr, "b")
    if style == "i":
        _put(rpr, "i", _RPR_ORDER)
        _put(rpr, "iCs", _RPR_ORDER)
    if flagged:
        _put(rpr, "shd", _RPR_ORDER, {"val": "clear", "color": "auto", "fill": HIGHLIGHT})
    r = rpr.makeelement(qn("w:r"), {})
    r.append(rpr)
    t = r.makeelement(qn("w:t"), {})
    t.text = docgen._xml_text(text)
    t.set(SPACE, "preserve")
    r.append(t)
    return r


def _paragraph(ppr, rpr, segs, indent: int = 0):
    ppr = copy.deepcopy(ppr)
    if indent:
        _put(ppr, "ind", _PPR_ORDER, {"left": str(INDENT * indent)})
    p = ppr.makeelement(qn("w:p"), {})
    p.append(ppr)
    for text, style, flag in segs:
        if text:
            p.append(_run(rpr, text, style, bool(flag)))
    return p


def _cell(proto: _Proto, col: int, paragraphs, merge: Optional[str] = None, shade: bool = False):
    tc = proto.tcpr[col].makeelement(qn("w:tc"), {})
    tcpr = copy.deepcopy(proto.tcpr[col])
    if merge:
        _put(tcpr, "vMerge", _TCPR_ORDER, {"val": "restart"} if merge == "restart" else None)
    if shade:
        _put(tcpr, "shd", _TCPR_ORDER, {"val": "clear", "color": "auto", "fill": HIGHLIGHT})
    tc.append(tcpr)
    for p in paragraphs or [_paragraph(proto.ppr[col], proto.rpr[col], [])]:
        tc.append(p)
    return tc


def _columns(header_tr) -> dict:
    """Grid index of the stt / hd / name / qty columns from the header row texts."""
    names = [fold("".join(t.text or "" for t in tc.iter(qn("w:t")))) for tc in header_tr.findall(qn("w:tc"))]
    cols = {"stt": 0, "hd": None, "name": None, "qty": None}
    for i, n in enumerate(names):
        if "theo hd" in n or n.endswith(" hd"):
            cols["hd"] = i
        elif "ten hang" in n or "chung loai" in n:
            cols["name"] = i
        elif "so luong" in n:
            cols["qty"] = i
    cols["name"] = cols["name"] if cols["name"] is not None else len(names) - 2
    cols["qty"] = cols["qty"] if cols["qty"] is not None else len(names) - 1
    return cols


def _result_table(body):
    for i, tbl in enumerate(body.iter(qn("w:tbl"))):
        tr = tbl.find(qn("w:tr"))
        if tr is None:
            continue
        head = fold("".join(t.text or "" for t in tr.iter(qn("w:t"))))
        if head.startswith("stt") and ("ten hang" in head or "chung loai" in head):
            return i, tbl
    return None, None


def _width(tc, w: int) -> None:
    tcpr = tc.find(qn("w:tcPr"))
    if tcpr is None:
        tcpr = tc.makeelement(qn("w:tcPr"), {})
        tc.insert(0, tcpr)
    _put(tcpr, "tcW", _TCPR_ORDER, {"w": str(w), "type": "dxa"})


def _add_hd_column(tbl, header_tr, proto: _Proto, name_col: int) -> None:
    """Insert the "contract item number" column after STT, as wide as STT, the width taken from the name column."""
    grid = tbl.find(qn("w:tblGrid")).findall(qn("w:gridCol"))
    width = int(grid[0].get(qn("w:w")) or 0)
    name_w = max(0, int(grid[name_col].get(qn("w:w")) or 0) - width)
    grid[name_col].set(qn("w:w"), str(name_w))
    grid[0].addnext(copy.deepcopy(grid[0]))
    head = header_tr.findall(qn("w:tc"))
    new = copy.deepcopy(head[0])
    ts = list(new.iter(qn("w:t")))
    for t in ts[1:]:
        t.getparent().remove(t)
    if ts:
        ts[0].text = "STT theo HĐ"
    head[0].addnext(new)
    _width(head[name_col], name_w)
    for lst in (proto.tcpr, proto.ppr, proto.rpr, proto.title_ppr, proto.title_rpr):
        lst.insert(1, copy.deepcopy(lst[0]))
    _put(proto.tcpr[name_col + 1], "tcW", _TCPR_ORDER, {"w": str(name_w), "type": "dxa"})


def _template_bytes() -> bytes:
    return TEMPLATE_PATH.read_bytes()


def _fill_info(doc, info: dict) -> None:
    """Certificate number ("so"), date ("ngay") and requesting company ("don_vi") when given; the template's otherwise."""
    for p in doc.paragraphs:
        text = p.text.strip()
        for key, start in (("so", "Số:"), ("ngay", "Ngày:")):
            if text.startswith(start) and (info.get(key) or "").strip():
                docgen._set_after_label(p, p.text[: p.text.index(":") + 1] + " ", info[key].strip())
    if (info.get("don_vi") or "").strip() and doc.tables:
        for row in doc.tables[0].rows:
            if fold(" ".join(c.text for c in row.cells[:-1])).startswith("don vi yeu cau"):
                docgen._set_cell(row.cells[-1], info["don_vi"].strip())


def build(draft: CertDraft, template: Optional[bytes] = None, info: Optional[dict] = None) -> bytes:
    """The certificate .docx: the template (header, general info, page setup, signature kept) with its result table
    replaced by the draft's machines in the inspector's layout. `info` ({"so", "ngay", "don_vi"}) fills the header."""
    doc = Document(BytesIO(template if template is not None else _template_bytes()))
    docgen._drop_comment_parts(doc)
    _, tbl = _result_table(doc.element.body)
    if tbl is None:
        raise ValueError("template has no result table (header row 'STT | Tên hàng, chủng loại | Số lượng')")
    trs = tbl.findall(qn("w:tr"))
    header = trs[0]
    cols = _columns(header)
    data = [tr for tr in trs[1:] if tr.find(qn("w:trPr") + "/" + qn("w:tblHeader")) is None]
    proto_tr = next((tr for tr in data if "".join(t.text or "" for t in tr.findall(qn("w:tc"))[0].iter(qn("w:t"))).strip()),
                    data[0] if data else header)
    ncols = len(header.findall(qn("w:tc")))
    proto = _Proto(proto_tr, ncols)
    for tr in data:
        tbl.remove(tr)
    plan = layout(draft, hd=cols["hd"] is not None)
    if plan["hd"] and cols["hd"] is None:
        _add_hd_column(tbl, header, proto, cols["name"])
        cols = {"stt": 0, "hd": 1, "name": cols["name"] + 1, "qty": cols["qty"] + 1}
        ncols += 1
    for row in plan["rows"]:
        tr = tbl.makeelement(qn("w:tr"), {})
        for col in range(ncols):
            merge = row["merge"] if col in (cols["stt"], cols["hd"]) else None
            paras = None
            if col == cols["name"]:
                paras = []
                for i, segs in enumerate(row["lines"]):
                    title = row["kind"] == "machine" and i == 0
                    paras.append(_paragraph(proto.title_ppr[col] if title else proto.ppr[col],
                                            proto.title_rpr[col] if title else proto.rpr[col], segs, row["indent"]))
            elif col == cols["qty"] and row["qty"]:
                paras = [_paragraph(proto.ppr[col], proto.rpr[col], [(row["qty"], "", None)])]
            elif col == cols["stt"] and row["stt"]:
                paras = [_paragraph(proto.ppr[col], proto.rpr[col], [(row["stt"], "", None)])]
            elif col == cols["hd"] and row["kind"] == "machine" and row["hd"]:
                paras = [_paragraph(proto.ppr[col], proto.rpr[col], [(row["hd"], "", None)])]
            tr.append(_cell(proto, col, paras, merge, shade=col == cols["qty"] and not row["qty"].strip()))
        tbl.append(tr)
    _fill_info(doc, info or {})
    if plan["appendix"]:
        docgen._add_appendix(doc.element.body, plan["appendix"])
        for section in doc.sections:
            docgen._page_total(section.footer._element)
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ---------- HTML ----------

PREVIEW_CSS = """.cert-table{border-collapse:collapse;width:100%}.cert-table td,.cert-table th{border:1px solid #444;padding:2px 6px;vertical-align:middle}
.cert-table td.stt,.cert-table td.qty,.cert-table th{text-align:center}.cert-table .line{margin:1px 0}.cert-table .lvl3{padding-left:1.5em}
.cert-table .lvl4{padding-left:3em}.cert-table .from-label{color:#0645ad}.cert-table .flagged{color:#c00;background:#ff0;font-weight:bold}"""


def _seg_html(text, style, flag) -> str:
    out = html.escape(text, quote=False)
    if style == "b":
        return f"<b>{out}</b>"
    if style == "i":
        return f"<i>{out}</i>"
    if style == "label":
        if flag:
            return f'<span class="from-label flagged" title="{html.escape(flag)}">{out}</span>'
        return f'<span class="from-label">{out}</span>'
    return out


def preview_html(draft: CertDraft) -> str:
    """The result table of the certificate as HTML: merged STT cells as rowspan, label values in .from-label, flagged
    values also in .flagged (title = the doubt)."""
    plan = layout(draft)
    head = "<th>STT</th>" + ("<th>STT theo HĐ</th>" if plan["hd"] else "") + "<th>Tên hàng, chủng loại</th><th>Số lượng</th>"
    rows = []
    for row in plan["rows"]:
        cells = []
        stt_cols = [row["stt"]] + ([row["hd"] if row["kind"] == "machine" else ""] if plan["hd"] else [])
        for value in stt_cols:
            if row["kind"] == "machine":
                cells.append(f'<td class="stt">{html.escape(value)}</td>')
            elif row["span"]:
                cells.append(f'<td class="stt merged" rowspan="{row["span"]}"></td>')
        lvl = f" lvl{row['level']}" if row["kind"] == "node" and row["level"] >= 3 else ""
        lines = "".join(f'<div class="line{lvl}">{"".join(_seg_html(*s) for s in segs) or "&nbsp;"}</div>' for segs in row["lines"])
        qty = html.escape(row["qty"])
        missing = "" if row["qty"].strip() else ' flagged no-qty" title="Không có số lượng trong cấu hình'
        cells.append(f'<td class="name">{lines}</td><td class="qty{missing}">{qty}</td>')
        kind = "machine" if row["kind"] == "machine" else f"node level{row['level']}"
        node_id = html.escape(row["id"])
        rows.append(f'<tr class="{kind}" data-node="{node_id}" data-id="{node_id}">{"".join(cells)}</tr>')
    appendix = ""
    if plan["appendix"]:
        body = etree.Element(qn("w:body"))
        docgen._add_appendix(body, plan["appendix"])
        appendix = draft_export._blocks_html(body, set())
    return (f'<div class="cert-preview"><style>{PREVIEW_CSS}</style><table class="cert-table"><thead><tr data-node="">{head}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>{appendix}</div>')


# ---------- reading a finished certificate ----------

def _cell_lines(tc) -> List[tuple]:
    """[(text, left indent in twips)] of a cell: one per paragraph / manual line break, blank lines dropped."""
    out = []
    for p in tc.iter(qn("w:p")):
        ind = p.find(qn("w:pPr") + "/" + qn("w:ind"))
        left = 0
        if ind is not None:
            raw = ind.get(qn("w:left")) or ind.get(qn("w:start")) or "0"
            left = int(raw) if re.fullmatch(r"-?\d+", raw) else 0
        parts = [""]
        for r in p.iter(qn("w:r")):
            for child in r:
                if child.tag == qn("w:t"):
                    parts[-1] += child.text or ""
                elif child.tag == qn("w:tab"):
                    parts[-1] += "\t"
                elif child.tag == qn("w:noBreakHyphen"):
                    parts[-1] += "-"
                elif child.tag == qn("w:cr") or (child.tag == qn("w:br") and child.get(qn("w:type")) in (None, "textWrapping")):
                    parts.append("")
        out.extend((_nfc(s).strip(), left) for s in parts if s.strip())
    return out


def _grid_cells(tr) -> dict:
    """{grid column: tc} of a row (gridSpan aware)."""
    out, col = {}, 0
    for tc in tr.findall(qn("w:tc")):
        span = tc.find(qn("w:tcPr") + "/" + qn("w:gridSpan"))
        n = int(span.get(qn("w:val"))) if span is not None and (span.get(qn("w:val")) or "").isdigit() else 1
        out[col] = tc
        col += n
    return out


def vmerge(tc) -> Optional[str]:
    vm = tc.find(qn("w:tcPr") + "/" + qn("w:vMerge")) if tc is not None else None
    return None if vm is None else (vm.get(qn("w:val")) or "continue")


def qty_of(raw: str) -> Qty:
    raw = (raw or "").strip()
    m = re.match(r"^(\d+(?:[.,]\d+)?)\s*(.*)$", raw)
    if not m:
        return {"n": None, "unit": raw, "raw": raw}
    return {"n": float(m.group(1).replace(",", ".")), "unit": m.group(2).strip(), "raw": raw}


def _printed_pairs(codes, refs, lots):
    """Only repeated headings establish groups, never two lists of the same length."""
    repeated = {key for key in ("ref", "lot") if sum(k == key for k, _ in codes) > 1}
    if not repeated:
        return []
    # New certificates group by LOT; older ones used repeated REF/LOT blocks.
    headings = [k for k, _ in codes if k in repeated]
    first = "lot" if "lot" in repeated else "ref"
    if headings == ["ref", "lot"] * headings.count("lot"):
        first = "ref"
    groups = []
    current = None
    for key, values in codes:
        if key == first:
            current = {"ref": "", "lot": [], "sn": []}
            groups.append(current)
            if first == "lot" and len(refs) == 1:
                current["ref"] = refs[0]
            if first == "ref" and len(lots) == 1:
                current["lot"] = lots
        elif current is None:
            if key == "ref" and len(refs) > 1:
                groups.extend({"ref": ref, "lot": [], "sn": []} for ref in values)
            continue
        if key == "ref":
            current["ref"] = "; ".join(values)
        elif key == "lot":
            current["lot"] = values
        elif not any(cert_import.APPENDIX_NOTE.search(v) for v in values):
            current["sn"].extend(values)
    return groups


def split_label(lines: List[str]) -> tuple:
    """(lines kept, LabelFields) of a printed row: REF / LOT / SN / year lines move to the label; Model lines stay and
    their (first) value is the label's model. Label lines with no value stay as written."""
    kept, label = [], {}
    refs, lots, sns, years, codes = [], [], [], [], []
    for line in (part for raw in lines for part in _paired_codes(raw)):
        key, value = _split_kv(line)
        field = label_field(key, value) if key is not None else None
        if field is None or not value:
            kept.append(line)
        elif field == "model":
            kept.append(line)
            label.setdefault("model", value)
        elif field == "year":
            years.append(value)
        else:
            values = _values(value)
            codes.append((field, values))
            {"ref": refs, "lot": lots, "sn": sns}[field].extend(values)
    refs, lots = docgen._uniq(refs), docgen._uniq(lots)
    pairs = _printed_pairs(codes, refs, lots)
    if pairs:
        label["pairs"] = pairs
    if refs:
        label["ref"] = "; ".join(refs)
    if lots:
        label["lot"] = lots
    if sns:
        label["sn"] = sns
    if years:
        label["year"] = "; ".join(years)
    return kept, label


def _restore_serials(label, entry):
    slots = entry["slots"]
    label["sn"] = [sn for sn in slots if sn]
    # Only our own numbered appendix captions explicitly identify serial ranges.
    groups = {}
    for start, end, codes in re.findall(r"STT (\d+)–(\d+) \(([^)]+)\)", entry.get("code", "")):
        _, pair = split_label(codes.split(", "))
        if not (1 <= int(start) <= int(end) <= len(slots)):
            continue
        ref, lots = pair.get("ref", ""), pair.get("lot", [])
        if not (ref or lots) or (ref and ref not in _values(label.get("ref"))) or not set(lots) <= set(label.get("lot", [])):
            continue
        group = groups.setdefault((ref, tuple(lots)), {"ref": ref, "lot": lots, "sn": []})
        group["sn"].extend(s for s in slots[int(start) - 1:int(end)] if s)
    if groups:
        for pair in label.get("pairs") or []:
            groups.setdefault((pair["ref"], tuple(pair["lot"])), pair)
        label["pairs"] = list(groups.values())
        # A shared REF/LOT line can also include a component with no serials.
        for ref in _values(label.get("ref")):
            if not any(ref == p["ref"] for p in groups.values()):
                label["pairs"].append({"ref": ref, "lot": [], "sn": []})
        for lot in label.get("lot", []):
            if not any(lot in p["lot"] for p in groups.values()):
                label["pairs"].append({"ref": "", "lot": [lot], "sn": []})


def _bullet(text: str, left: int) -> tuple:
    """(level, text without bullet) of a child row's first line."""
    m = re.match(r"^([-–—+•*])\s*", text)
    if not m:
        return 1, text
    level = 2 + max(0, round(left / INDENT))
    if m.group(1) == "+":
        level = max(level, 3)
    return level, text[m.end():]


def read_final(docx: bytes) -> CertDraft:
    """A finished certificate's result table as a CertDraft (machines in document order, child levels, quantities,
    label values split out into `label`)."""
    doc = Document(BytesIO(docx))
    index, tbl = _result_table(doc.element.body)
    draft: CertDraft = {"machines": [], "unplaced": [], "warnings": [], "files": []}
    if tbl is None:
        draft["warnings"].append("Không tìm thấy bảng kết quả (STT | Tên hàng, chủng loại | Số lượng).")
        return draft
    trs = tbl.findall(qn("w:tr"))
    cols = _columns(trs[0])
    machine, stack, ids = None, [], set()
    for r, tr in enumerate(trs[1:], start=1):
        cells = _grid_cells(tr)
        name = _cell_lines(cells[cols["name"]]) if cols["name"] in cells else []
        qty = " ".join(t for t, _ in _cell_lines(cells[cols["qty"]])) if cols["qty"] in cells else ""
        stt_tc = cells.get(cols["stt"])
        stt = " ".join(t for t, _ in _cell_lines(stt_tc)) if stt_tc is not None and vmerge(stt_tc) != "continue" else ""
        hd_tc = cells.get(cols["hd"]) if cols["hd"] is not None else None
        hd = " ".join(t for t, _ in _cell_lines(hd_tc)) if hd_tc is not None and vmerge(hd_tc) != "continue" else ""
        if not name and not qty and not stt:
            continue
        source = {"table": index, "row": r}
        texts = [t for t, _ in name]
        if stt:
            title, rest = (texts[0] if texts else ""), texts[1:]
            intro = DEFAULT_INTRO
            if rest and intro_tail(rest[-1]) == 0:
                intro = rest.pop()
            else:
                draft["warnings"].append(f"Dòng {r}: máy STT {stt} không có dòng “{DEFAULT_INTRO}”.")
            kept, label = split_label(rest)
            key = hd or stt
            mid = f"m{key}"
            while mid in ids:
                mid += "'"
            ids.add(mid)
            machine = {"id": mid, "stt": key, "title": title, "lines": kept, "qty": qty_of(qty), "intro": intro,
                       "children": [], "label": label, "source": source}
            if cols["hd"] is not None:
                machine["stt_hd"] = hd
            draft["machines"].append(machine)
            stack = []
            continue
        if machine is None:
            draft["unplaced"].append({**source, "text": " / ".join(texts)})
            continue
        level, text = _bullet(texts[0] if texts else "", name[0][1] if name else 0)
        rest = texts[1:]
        intro = False
        if rest and fold(rest[-1]) == fold(DEFAULT_INTRO):
            rest.pop()
            intro = True
        elif intro_tail(text) >= 0 or (rest and intro_tail(rest[-1]) >= 0):
            intro = True
        kept, label = split_label(rest)
        level = min(level, len(stack) + 1)
        stack = stack[:level - 1]
        siblings = stack[-1]["children"] if stack else machine["children"]
        if stack:
            stack[-1]["intro"] = True
        node = {"id": f"{(stack[-1] if stack else machine)['id']}/{len(siblings) + 1}", "text": text, "lines": kept,
                "qty": qty_of(qty), "level": level, "intro": intro, "children": [], "label": label, "source": source}
        siblings.append(node)
        stack.append(node)
    marked = [part["label"] for m in draft["machines"] for part in [m, *_walk(m["children"])]
              if any(cert_import.APPENDIX_NOTE.search(s) for s in part["label"].get("sn", []))]
    if marked:
        blocks = cert_import._blocks(doc.element.body)
        start = next((i for i, b in enumerate(blocks) if b[0] == "p" and cert_import.APPENDIX.match(" ".join(b[1]))), None)
        tables = cert_import._appendix_blocks(blocks, start) if start is not None else []
        if len(marked) != len(tables):
            draft["warnings"].append("Số bảng phụ lục không khớp số dòng tham chiếu SN.")
        for label, entry in zip(marked, tables):
            _restore_serials(label, entry)
    return draft
