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
FIELDS = [("model", "Model"), ("ky_ma_hieu", "Ký mã hiệu"), ("ref", "REF"), ("lot", "LOT"), ("year", "Năm sản xuất"), ("maker", "Hãng sản xuất"),
          ("country", "Nước sản xuất")]
ITEM_KEYS = {"main": {"model": "model", "ky_ma_hieu": "ky_ma_hieu", "ref": "ref", "lot": "lot", "year": "nam_sx", "maker": "hang_sx", "country": "nuoc_sx"},
             "acc": {"model": "model", "ky_ma_hieu": "ky_ma_hieu", "ref": "ref", "lot": "lot", "year": "nam", "maker": "hang", "country": "nuoc"}}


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


def _insert_label_block(meta, row, where, change):
    """Fill empty code lines together so that repeated LOT/REF/SN stay adjacent."""
    if meta["phu_luc"] or meta["multi"]:
        return False
    codes = list(row.get("code_lines") or [])
    if row["values"].get("year") and "year" not in meta["at"]:
        codes.append(("Năm sản xuất", row["values"]["year"]))
    if not any(k != "SN" for k, _ in codes):
        return False
    existing = [meta["at"][f] for f in ("ref", "lot", "sn") if f in meta["at"]]
    if any(not _blank(_value(line)) for line in existing) or len(existing) > len(codes):
        return False
    lines = [x for x in meta["lines"] if getattr(x, "p", None) is not None]
    if not lines:
        return False
    existing.sort(key=lambda x: next(i for i, line in enumerate(lines) if line is x))
    anchor = existing[-1] if existing else next((meta["at"][k] for k in ("ky_ma_hieu", "model") if k in meta["at"]), lines[0])
    own = sum(x.p is anchor.p for x in lines) == 1
    text = [f"{k}: {v}" for k, v in codes]

    def write():
        for line, value in zip(existing, text):
            nodes = [n for n, _, _ in _segment(line.p, line.seg) if n.tag == qn("w:t")]
            if not nodes:
                raise ValueError("Không thể điền dòng tem trong bản nháp.")
            _set_t(nodes[0], value)
            for n in nodes[1:]:
                _set_t(n, "")
        for value in reversed(text[len(existing):]):
            insert_line(anchor, value, own)

    change(f"{row['group_id']}|{row['key']}|labels", where, "Thông tin tem", "", "\n".join(text), "new_line", write)
    return True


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


def _work(cert_id: str, data: dict, body, apply: bool) -> dict:
    locs: dict = {}
    parsed = ci.parse(body, locs)
    prev = docgen.build_preview(data)
    rows = {(r["group_id"], r["key"]): r for r in prev["rows"]}
    picks = set(data.get("draft_picks") or [])
    base = base_of(cert_id, data)
    doc_id = base[0] if base else None
    changes, conflicts, notes, edits = [], [], [], []

    def change(cid, row, label, old, new, why, do):
        changes.append({"id": cid, "row": row, "label": label, "old": old, "new": new, "why": why})
        edits.append(do)

    def conflict(cid, row, label, draft, photo, pickable=True):
        conflicts.append({"id": cid, "row": row, "label": label, "draft": draft, "photo": photo, "picked": pickable and cid in picks, "pickable": pickable})

    order = 0
    original_count = len(parsed["groups"])
    added = 0
    # The importer matches appendix tables to marked rows in Word order, not in UI order.
    positions = {(i, key): (i, j) for i, loc in enumerate(locs["groups"])
                 for j, key in enumerate(["main", *loc["accs"]])}
    new_blocks = {}
    for index, g in enumerate(data.get("groups") or [], start=1):
        src = g.get("source") or {}
        name = (g.get("item") or {}).get("ten_hang") or ""
        if _request_group(g):
            added += 1
            number = original_count + added
            extra = [r for r in prev["rows"] if r["group_id"] == g["id"]]
            for j, row in enumerate(extra):
                if row["phu_luc"]:
                    new_blocks[number - 1, j] = prev["appendix"][row["appendix_index"]]
            change(f"{g['id']}|add", f"Danh mục {number:02d}", "Bổ sung", "", name, "append",
                   lambda r=extra, s=src, n=number: _append_rows(locs, r, s, n))
            continue
        if src.get("kind") != "draft" or src.get("doc") != doc_id:
            notes.append(f"Danh mục {index:02d} “{name}” không có trong chứng thư nháp – không được ghi vào file (thêm vào bản nháp rồi tải lại).")
            continue
        at = src.get("idx")
        at = at if isinstance(at, int) else order
        order += 1
        if at >= len(locs["groups"]):
            notes.append(f"Danh mục {index:02d} “{name}”: không tìm thấy dòng tương ứng trong chứng thư nháp.")
            continue
        loc, pg = locs["groups"][at], parsed["groups"][at]
        ov_all = g.get("overrides") or {}
        item = g.get("item") or {}
        parts = [("main", "main", item, pg["item"], loc["main"])]
        orig_accs = {a["key"]: a for a in pg["item"]["phu_kien"]}
        seen = set()
        for a in item.get("phu_kien") or []:
            dk = a.get("dk") or a.get("key")
            if dk in loc["accs"] and dk not in seen:
                seen.add(dk)
                parts.append((a.get("key"), dk, a, orig_accs[dk], loc["accs"][dk]))
            else:
                notes.append(f"{_row_name(index, 'acc', a)}: thêm trong app, không có trong chứng thư nháp – không được ghi vào file.")
        for key, dk, part, orig, meta in parts:
            row = rows.get((g.get("id"), key))
            if not row:
                continue
            kind = "main" if key == "main" else "acc"
            where = _row_name(index, key, part)
            values = row.get("values") or {}
            ov = ov_all.get(key) or {}
            block = _insert_label_block(meta, row, where, change)
            for field, label in FIELDS:
                if field in meta["multi"] or (block and field in ("ref", "lot")):
                    continue
                line = meta["at"].get(field)
                if line is None or (field == "ky_ma_hieu" and "model" in meta["at"]):
                    continue
                old, want = _value(line), (values.get(field) or "").strip()
                if not want or _same(field, old, want):
                    continue
                item_key = ITEM_KEYS[kind][field]
                user = bool((ov.get(field) or "").strip()) or not _same(field, part.get(item_key, ""), orig.get(item_key, ""))
                cid = f"{g.get('id')}|{key}|{field}"
                if not (_blank(old) or user):
                    conflict(cid, where, label, old, want)
                if _blank(old) or user or cid in picks:
                    why = "blank" if _blank(old) else "user" if user else "pick"
                    change(cid, where, re.split(r"[:：]", line, 1)[0].strip() or label, old, want, why,
                           lambda line=line, want=want: set_value(line, want))
            if block:
                entry = prev["appendix"][row["appendix_index"]] if row["phu_luc"] else None
            else:
                entry = _sn(g, key, dk, at, part, orig, meta, row, prev, parsed, locs, where, picks, change, conflict, notes)
            if entry:
                new_blocks[positions[at, dk]] = entry
    count_cell = locs.get("count")
    if added and count_cell is not None:
        old = ci._text(ci._cell_lines(count_cell))
        match = re.fullmatch(r"(\d+)(\s+danh\s+mục[.]?)", old, re.I)
        if match and int(match[1]) == original_count:
            new = str(original_count + added).zfill(len(match[1])) + match[2]
            change("info|count", "Thông tin chung", "Số lượng", old, new, "append", lambda: set_cell(count_cell, new))
        else:
            notes.append("Kiểm tra số lượng chung: giữ nguyên nội dung trong bản nháp.")
    if apply:
        for do in edits:
            do()
        existing = [(positions[r["group"], r["key"]], start)
                    for entry, start in zip(parsed["appendix"], locs["appendix_starts"])
                    if (r := entry.get("row"))]
        heading = not locs["appendix_heading"]
        for pos, entry in sorted(new_blocks.items()):
            anchor = next((start for other, start in existing if other > pos), None)
            docgen._add_appendix(body, [entry], heading=heading, before=anchor)
            heading = False
    return {"changes": changes, "conflicts": conflicts, "notes": notes, "warnings": parsed["warnings"]}


def _extend_slots(last, size, want):
    """Continue an existing serial grid without changing its original column widths or numbering."""
    tr = next(last.iterancestors(qn("w:tr")))
    cells = tr.findall(qn("w:tc"))
    start = cells.index(last) + 1
    if len(cells) % 2 or start % 2:
        raise ValueError("Bảng phụ lục không có cặp cột STT và Serial.")
    for i in range(size, len(want)):
        if start >= len(cells) or any(ci._cell_lines(c) for c in cells[start:start + 2]):
            new = etree.Element(qn("w:tr"))
            for proto in cells:
                tc = etree.SubElement(new, qn("w:tc"))
                props = proto.find(qn("w:tcPr"))
                if props is not None:
                    tc.append(copy.deepcopy(props))
                p = proto.find(qn("w:p"))
                if p is not None:
                    tc.append(docgen._make_paragraph(p, ""))
            docgen._strip_ids(new)
            tr.addnext(new)
            tr, cells, start = new, new.findall(qn("w:tc")), 0
        set_cell(cells[start], str(i + 1))
        set_cell(cells[start + 1], want[i])
        start += 2


def _sn(g, key, dk, at, part, orig, meta, row, prev, parsed, locs, where, picks, change, conflict, notes):
    values = row.get("values") or {}
    if row.get("appendix_index") is not None:
        want = list(prev["appendix"][row["appendix_index"]]["sns"])
    else:
        want = ci._sns(values.get("sn") or "")
    want = [ci.nfc(s).strip() for s in want]
    base_id = f"{g.get('id')}|{key}|sn"
    block = next((b for b, entry in enumerate(parsed["appendix"]) if entry.get("row") == {"group": at, "key": dk}), None)
    if not any(want) and not row["phu_luc"]:
        return
    if meta["phu_luc"] and block is not None:
        cells, slots = locs["appendix"][block], parsed["appendix"][block]["slots"]
        if cells.get(len(slots)) is not None and any(want[len(slots):]):
            change(f"{base_id}#extend", where, "Số ô phụ lục", str(len(slots)), str(len(want)), "appendix",
                   lambda values=want: _extend_slots(cells[len(slots)], len(slots), values))
            want = want[:len(slots)]
        missing = 0
        for n, value in enumerate(want, start=1):
            if not value:
                continue
            tc = cells.get(n)
            if tc is None:
                missing += 1
                continue
            old = slots[n - 1] if n - 1 < len(slots) else ""
            if _same("sn", old, value):
                continue
            cid = f"{base_id}#{n}"
            if not _blank(old):
                conflict(cid, where, f"SN (phụ lục, ô {n})", old, value)
            if _blank(old) or cid in picks:
                change(cid, where, f"SN (phụ lục, ô {n})", old, value, "blank" if _blank(old) else "pick", lambda tc=tc, value=value: set_cell(tc, value))
        if missing:
            notes.append(f"{where}: phụ lục trong chứng thư nháp thiếu {missing} ô cho SN đọc từ ảnh – thêm ô vào bản nháp.")
        return
    joined = "; ".join(s for s in want if s)
    line = meta["at"].get("sn")
    multi = "sn" in meta["multi"]
    old = "; ".join(orig.get("sn_doc") or []) if multi else _value(line) if line is not None else ""
    keep = False
    if not meta["phu_luc"] and not _blank(old) and not _same("sn", old, joined):
        conflict(base_id, where, "SN", old, joined, pickable=not multi)
        keep = multi or base_id not in picks
    # Apply the threshold to the serials actually chosen for export. A rejected
    # photo suggestion must never replace an inspector's list in the appendix.
    chosen = docgen._doc_slots(orig) if keep else want
    manual = ((g.get("overrides") or {}).get(key) or {}).get("phu_luc")
    entry = None
    if manual or docgen.needs_appendix(chosen):
        if row["phu_luc"]:
            entry = {**prev["appendix"][row["appendix_index"]], "sns": chosen, "total": len(chosen)}
        else:
            title = part.get("ten_hang") if key == "main" else part.get("ten")
            entry = docgen._appendix_entry(f"{at + 1}. {title}: {row['qty']}", docgen._code_line(values, key == "main"), chosen)
        joined = docgen.PHU_LUC_NOTE
    elif keep:
        return
    if line is None:
        if key == "main" or part.get("co_tem") or entry:
            lines = [x for x in meta["lines"] if getattr(x, "p", None) is not None]
            if meta.get("header") and lines and lines[-1] == meta["header"]:
                lines = lines[:-1]
            anchor = next((meta["at"][f] for f in ("lot", "ref", "ky_ma_hieu", "model") if f in meta["at"]), lines[-1] if lines else None)
            if anchor is not None:
                own = sum(1 for x in lines if x.p is anchor.p) == 1
                change(base_id, where, "SN (dòng mới)", "", joined, "new_line", lambda a=anchor, own=own: insert_line(a, f"SN: {joined}", own))
                return entry
        return
    if entry:
        def move_to_appendix():
            for target in meta["lines"]:
                hit = ci._split_line(target)
                if hit and hit[0] == "sn" and not set_value(target, joined):
                    raise ValueError("Không thể cập nhật dòng SN trong bản nháp.")
        change(base_id, where, "SN", "", f"{joined} ({sum(bool(s) for s in chosen)} SN)", "appendix", move_to_appendix)
        return entry
    if _same("sn", old, joined):
        return
    fill = meta["phu_luc"] or _blank(old)
    if fill or (base_id in picks and not multi):
        change(base_id, where, "SN", old, joined, "blank" if fill else "pick", lambda line=line: set_value(line, joined))


def plan(cert_id: str, data: dict) -> Optional[dict]:
    """What the export would change in the draft, or None when the certificate has no stored draft (docgen export)."""
    base = base_of(cert_id, data)
    if not base:
        return None
    raw = base[1].read_bytes()
    z, name, root = _load(raw)
    out = _work(cert_id, data, root.find(qn("w:body")), apply=False)
    return {"base": base[0], **out}


def export(cert_id: str, data: dict) -> Optional[bytes]:
    base = base_of(cert_id, data)
    if not base:
        return None
    raw = base[1].read_bytes()
    z, name, root = _load(raw)
    out = _work(cert_id, data, root.find(qn("w:body")), apply=True)
    if not out["changes"]:
        return raw
    return _save(raw, z, name, root)


# ---------- preview: the exported draft as HTML ----------

def _esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _on(rpr, tag: str) -> bool:
    el = rpr.find(qn(tag)) if rpr is not None else None
    return el is not None and el.get(qn("w:val"), "true") not in ("0", "false", "none")


def _para_html(p, changed: set) -> str:
    parts = []
    for r in p.iter(qn("w:r")):
        rpr = r.find(qn("w:rPr"))
        text = ""
        for node in r:
            if node.tag == qn("w:t"):
                text += node.text or ""
            elif node.tag == qn("w:tab"):
                text += "\t"
            elif node.tag in (qn("w:br"), qn("w:cr")):
                text += "\n"
        if not text:
            continue
        html = _esc(text).replace("\n", "<br>")
        if _on(rpr, "w:b"):
            html = f"<b>{html}</b>"
        if _on(rpr, "w:i"):
            html = f"<i>{html}</i>"
        if _on(rpr, "w:u"):
            html = f"<u>{html}</u>"
        if r in changed:
            html = f'<mark title="Điền từ ảnh / chỉnh sửa trên web">{html}</mark>'
        parts.append(html)
    jc = p.find(f"{qn('w:pPr')}/{qn('w:jc')}")
    align = jc.get(qn("w:val")) if jc is not None else ""
    cls = ' class="center"' if align == "center" else ' class="right"' if align in ("right", "end") else ""
    return f"<p{cls}>{''.join(parts) or '&nbsp;'}</p>"


def _table_html(tbl, changed: set) -> str:
    # Word often puts the separator in its own narrow, borderless cell.
    # In the preview render these as label/value pairs, not a three-column data grid.
    fields = [tr.findall(qn("w:tc")) for tr in tbl.findall(qn("w:tr"))]
    if fields and all(len(c) >= 3 and ci._text(ci._cell_lines(c[-2])).strip() in (":", "：") for c in fields):
        pairs = []
        for cells in fields:
            title = " ".join(ci._text(ci._cell_lines(c)) for c in cells[:-2]).strip(" :：")
            pairs.append(f"<tr><td>{_esc(title)}:</td><td>{_blocks_html(cells[-1], changed)}</td></tr>")
        return f'<table class="info">{"".join(pairs)}</table>'
    rows = []
    for tr in tbl.findall(qn("w:tr")):
        cells = []
        for tc in tr.findall(qn("w:tc")):
            tcpr = tc.find(qn("w:tcPr"))
            span = tcpr.find(qn("w:gridSpan")) if tcpr is not None else None
            vmerge = tcpr.find(qn("w:vMerge")) if tcpr is not None else None
            colspan = f' colspan="{span.get(qn("w:val"))}"' if span is not None and span.get(qn("w:val"), "1") != "1" else ""
            if vmerge is not None and vmerge.get(qn("w:val"), "continue") == "continue":
                cells.append(f'<td{colspan} class="merged"></td>')
                continue
            cells.append(f"<td{colspan}>{_blocks_html(tc, changed)}</td>")
        rows.append(f"<tr>{''.join(cells)}</tr>")
    return f'<table class="draft-table">{"".join(rows)}</table>'


def _blocks_html(parent, changed: set) -> str:
    out = []
    for el in parent:
        if el.tag == qn("w:p"):
            out.append(_para_html(el, changed))
        elif el.tag == qn("w:tbl"):
            out.append(_table_html(el, changed))
        elif el.tag == qn("w:sdt"):
            content = el.find(qn("w:sdtContent"))
            if content is not None:
                out.append(_blocks_html(content, changed))
    return "".join(out)


def preview_html(cert_id: str, data: dict) -> Optional[str]:
    """The document the export would produce, as HTML (patched runs marked), or None without a stored draft."""
    base = base_of(cert_id, data)
    if not base:
        return None
    z, name, root = _load(base[1].read_bytes())
    body = root.find(qn("w:body"))
    before = {r: "".join(t.text or "" for t in r.iter(qn("w:t"))) for r in body.iter(qn("w:r"))}
    _work(cert_id, data, body, apply=True)
    changed = {r for r in body.iter(qn("w:r")) if before.get(r) != "".join(t.text or "" for t in r.iter(qn("w:t")))}
    return _blocks_html(body, changed)
