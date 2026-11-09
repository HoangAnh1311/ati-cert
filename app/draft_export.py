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


# ---------- run-level text editing ----------

def _segment(p, seg: int) -> list:
    """[(node, start, end)] of the text nodes of one manual-line-break segment of paragraph p, offsets in its raw text."""
    out, index, pos = [], 0, 0
    for r in p.iter(qn("w:r")):
        for child in r:
            if child.tag == qn("w:t"):
                size = len(child.text or "")
            elif child.tag in (qn("w:tab"), qn("w:ptab"), qn("w:noBreakHyphen")):
                size = 1
            elif child.tag == qn("w:cr") or (child.tag == qn("w:br") and child.get(qn("w:type")) in (None, "textWrapping")):
                index += 1
                continue
            else:
                continue
            if index == seg:
                out.append((child, pos, pos + size))
                pos += size
    return out


def _raw(nodes) -> str:
    return "".join((n.text or "") if n.tag == qn("w:t") else ("-" if n.tag == qn("w:noBreakHyphen") else " ") for n, _, _ in nodes)


def _set_t(node, text: str) -> None:
    node.text = text
    if text != text.strip():
        node.set(SPACE, "preserve")


def set_value(line, value: str) -> bool:
    """Replace the value after "Label:" in a document line, editing only the text nodes that hold it."""
    nodes = _segment(line.p, line.seg)
    raw = _raw(nodes)
    m = re.match(r"^(\s*[^:：]{1,80}?\s*[:：]\s*)(.*?)\s*$", raw, re.S)
    if not m:
        return False
    a, b = m.end(1), m.end(2)
    if a == b:
        value = ("" if m.group(1).endswith((" ", "\u00a0")) else " ") + value
        # an emptied value run keeps the value's own formatting; else the run holding "Label:"
        target = next((n for n, s, e in nodes if n.tag == qn("w:t") and s == e == a and n.getparent() is not nodes[0][0].getparent()), None)
        target = target if target is not None else next((n for n, s, e in reversed(nodes) if n.tag == qn("w:t") and s < a <= e), None)
        if target is None:
            return False
        _, s, _ = next(x for x in nodes if x[0] is target)
        k = a - s
        _set_t(target, (target.text or "")[:k] + value + (target.text or "")[k:])
        return True
    first = True
    for n, s, e in nodes:
        if n.tag != qn("w:t") or e <= a or s >= b:
            continue
        lo, hi = max(a, s) - s, min(b, e) - s
        text = n.text or ""
        _set_t(n, text[:lo] + (value if first else "") + text[hi:])
        first = False
    return not first


def _strip(el) -> None:
    for tag in ("w:bookmarkStart", "w:bookmarkEnd", "w:commentRangeStart", "w:commentRangeEnd", "w:proofErr"):
        for x in el.iter(qn(tag)):
            x.getparent().remove(x)


def insert_line(after, text: str, own_paragraph: bool) -> None:
    """A new line right after document line `after`: a manual line break + run inside its paragraph when the row's lines
    share paragraphs, else a copy of its paragraph (paragraph and run formatting kept) holding only `text`."""
    nodes = _segment(after.p, after.seg)
    proto = nodes[-1][0].getparent() if nodes else next(after.p.iter(qn("w:r")), None)
    if proto is None:
        return
    run = etree.SubElement(etree.Element(qn("w:x")), qn("w:r"))
    rpr = proto.find(qn("w:rPr"))
    if rpr is not None:
        run.append(copy.deepcopy(rpr))
    if own_paragraph:
        p = copy.deepcopy(after.p)
        for child in list(p):
            if child.tag != qn("w:pPr"):
                p.remove(child)
        p.append(run)
        _set_t(etree.SubElement(run, qn("w:t")), text)
        after.p.addnext(p)
        return
    etree.SubElement(run, qn("w:br"))
    _set_t(etree.SubElement(run, qn("w:t")), text)
    proto.addnext(run)


def set_cell(tc, text: str) -> None:
    """Put `text` in a table cell (an appendix serial slot), in its first text run, or a new run formatted like the
    paragraph mark / the neighbouring cell."""
    ts = list(tc.iter(qn("w:t")))
    if ts:
        _set_t(ts[0], text)
        for t in ts[1:]:
            t.text = ""
        return
    p = tc.find(qn("w:p"))
    if p is None:
        p = etree.SubElement(tc, qn("w:p"))
    run = etree.SubElement(p, qn("w:r"))
    mark = p.find(qn("w:pPr") + "/" + qn("w:rPr"))
    near = tc.getprevious()
    near_rpr = next(near.iter(qn("w:rPr")), None) if near is not None and near.tag == qn("w:tc") else None
    src = mark if mark is not None else near_rpr
    if src is not None:
        rpr = copy.deepcopy(src)
        rpr.tag = qn("w:rPr")
        run.append(rpr)
    _set_t(etree.SubElement(run, qn("w:t")), text)


# ---------- what changes ----------

def _blank(value) -> bool:
    return not re.sub(r"[\s.…\-–—_*?/xX]+", "", ci.nfc(value))


def _same(field: str, a, b) -> bool:
    a, b = ci.nfc(a).strip(), ci.nfc(b).strip()
    if field == "sn":
        return {ci._look(s) for s in ci._sns(a)} == {ci._look(s) for s in ci._sns(b)}
    if field in ("model", "ky_ma_hieu", "ref", "lot"):
        return ci.same_value("code", a, b) is None
    if field == "year":
        return sorted(re.findall(r"\d{4}", a)) == sorted(re.findall(r"\d{4}", b)) if re.search(r"\d{4}", a + b) else ci.fold(a) == ci.fold(b)
    if field == "country":
        return ci._country(a) == ci._country(b)
    return ci.fold(a) == ci.fold(b) or ci.fold(docgen.short_brand(a)) == ci.fold(docgen.short_brand(b))


def _value(line) -> str:
    hit = ci._split_line(line)
    return hit[2] if hit else ""


def _row_name(index: int, key: str, part: dict) -> str:
    return f"Danh mục {index:02d} · " + ("máy chính" if key == "main" else (part.get("ten") or "").lstrip("-+–• ").strip())


def _request_group(group: dict) -> bool:
    source = group.get("source") or {}
    return bool(source.get("file")) and source.get("kind") in (None, "request")


def has_supplement(data: dict) -> bool:
    groups = data.get("groups") or []
    return any((g.get("source") or {}).get("kind") == "draft" for g in groups) and any(map(_request_group, groups))


def _append_rows(locs, rows, source, number):
    """Copy cell styles from the draft, not its text, bookmarks, merge continuations or document fields."""
    original, layout = locs["result"]
    n, name = layout["n"], layout["name"]
    body = original[layout["header"] + 1:]
    template = next((r for r in body if len(r) == n and r[name] and all(c.tc is not None for c in r)), None)
    if not template:
        raise ValueError("Không tìm được dòng mẫu trong bảng kết quả.")
    table = template[name].tc.getparent().getparent()
    while table is not None and table.tag != qn("w:tbl"):
        table = table.getparent()
    if table is None:
        raise ValueError("Không tìm được bảng kết quả.")
    for row in rows:
        main = row["kind"] == "main"
        tr = etree.SubElement(table, qn("w:tr"))
        for col, cell in enumerate(template):
            tc = etree.SubElement(tr, qn("w:tc"))
            props = cell.tc.find(qn("w:tcPr"))
            if props is not None:
                props = copy.deepcopy(props)
                for merge in props.findall(qn("w:vMerge")):
                    props.remove(merge)
                tc.append(props)
            if col in (layout["stt"], layout["ref_stt"]) and len(rows) > 1:
                if props is None:
                    props = etree.SubElement(tc, qn("w:tcPr"))
                merge = etree.Element(qn("w:vMerge"))
                merge.set(qn("w:val"), "restart" if main else "continue")
                after = next((i for i, el in enumerate(props) if el.tag in (
                    qn("w:tcBorders"), qn("w:shd"), qn("w:tcMar"), qn("w:vAlign"))), len(props))
                props.insert(after, merge)
            value = ""
            if col == n - 1:
                value = row["qty"]
            elif main and col == layout["stt"]:
                value = f"{number:02d}"
            elif main and col == layout["ref_stt"]:
                value = str(source.get("stt") or number)
            lines = row["lines"] if col == name else [(value, None)]
            protos = cell.tc.findall(qn("w:p"))
            for i, (text, style) in enumerate(lines):
                proto = protos[min(int(i > 0), len(protos) - 1)] if protos else etree.Element(qn("w:p"))
                tc.append(docgen._make_paragraph(proto, text, style))
        docgen._strip_ids(tr)


