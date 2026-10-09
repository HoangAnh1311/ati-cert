import copy
import re
import unicodedata
from collections import Counter
from io import BytesIO

from docx import Document
from docx.oxml.ns import qn

from . import config, vision

FIELD_ORDER = ["model", "sn", "year", "maker", "country"]

DEFAULT_INFO = {
    "so": "",
    "ngay": "",
    "don_vi": "",
    "ten_hang": "Thiết bị Y tế",
    "noi_dung": "Số lượng, chủng loại, hãng, nước sản xuất, năm sản xuất, tình trạng",
    "cong_ty_yc": "",
    "bao_bi": "Carton kín, nẹp đai nhựa. Ngoài bao bì có nhãn ghi ký mã hiệu hàng hóa. Bên trong hàng được bọc PE hoặc đựng trong hộp carton nhỏ. Bao bì nguyên vẹn.",
    "tinh_trang": "Hàng thực tế kiểm tra đều mới, chưa qua sử dụng và có tình trạng bình thường.",
    "de_muc_kq": "Số lượng, chủng loại, hãng, nước sản xuất, năm sản xuất:",
    "dia_diem": "",
    "thoi_gian": "",
    "gdv": "",
    "giam_doc": "",
}


_BRAND_RE = re.compile(r"(?i)(tên\s+thương\s+mại|nhãn\s+hiệu)\s*:?[^;,\n()]*")


def _strip_brand(text) -> str:
    text = _BRAND_RE.sub("", nfc(text or ""))
    text = re.sub(r"\s*[;,]\s*(?=[;,)]|$)", "", text)
    text = re.sub(r"\(\s*\)", "", text)
    return re.sub(r"\s{2,}", " ", text).strip(" ;,-")


def _uniq(values):
    seen, out = set(), []
    for v in values:
        v = (v or "").strip()
        if v and v not in seen:
            seen.add(v)
            out.append(v)
    return out


def _qty(n, unit):
    n = float(n)
    number = f"{int(n):02d}" if n.is_integer() else f"{n:g}"
    return f"{number} {unit}".strip()


def _row_chips(group, chips, row_key):
    out = []
    for column in (group.get("cells") or {}).get(row_key, [])[: _units(group)]:
        for chip_id in column:
            chip = chips.get(chip_id)
            if chip and (chip.get("sn") or "").strip():
                out.append(chip)
    return out


_LEGAL = {"co", "ltd", "inc", "corp", "corporation", "company", "limited", "gmbh", "ag", "sa", "bv", "nv", "llc", "plc", "kk",
          "pty", "spa", "srl", "sdn", "bhd", "jsc", "se", "kg", "oy", "ab", "sas", "sarl", "pte", "lp", "cv"}
_DESCRIPTORS = {"electronics", "electronic", "global", "international", "industrial", "industries", "industry", "technology",
                "technologies", "group", "holdings", "holding", "manufacturing", "mfg", "medical", "medizin", "medizintechnik",
                "medizinsysteme", "systems", "system", "systeme", "healthcare", "instruments", "instrument", "distribution",
                "trading", "enterprise", "enterprises", "solutions", "products", "devices", "equipment", "imaging", "america",
                "europe", "asia", "japan", "china", "usa", "&"}
_COUNTRY_KEYS = None


def _is_country(text) -> bool:
    global _COUNTRY_KEYS
    if _COUNTRY_KEYS is None:
        names = set(vision.COUNTRIES) | set(vision.COUNTRIES.values()) | {"Nhật", "Hoa Kỳ", "Mỹ", "EU", "Châu Âu", "G7", "Hàn", "Trung Hoa"}
        _COUNTRY_KEYS = {_key(n) for n in names}
    parts = [p for p in re.split(r"[/;,]|\bhoặc\b", nfc(text or "")) if p.strip()]
    return bool(parts) and all(_key(p) in _COUNTRY_KEYS for p in parts)


def short_brand(name) -> str:
    """Brand as printed in the certificate: "LG Electronics Inc." -> "LG", "Philips Goldway (Shenzhen) Industrial Inc." -> "Philips Goldway"."""
    text = re.sub(r"\([^)]*\)", " ", nfc(name or "")).strip()
    if not text or _is_country(text):
        return ""
    first = re.split(r"\s*[,;]\s*", text)[0]
    words = first.split()
    kept = []
    for word in words:
        bare = re.sub(r"[^0-9a-zà-ỹđ&]", "", word.lower())
        if kept and (bare in _LEGAL or bare in _DESCRIPTORS):
            break
        if bare:
            kept.append(word.strip(".,"))
    return " ".join(kept) or text


def _pick_variant(values):
    """Most common value (compared loosely), written in its most natural case: "Dell" over "DELL"."""
    values = [v.strip() for v in values if v and v.strip()]
    if not values:
        return ""
    counts = Counter(_key(v) for v in values)
    top = counts.most_common(1)[0][0]
    variants = [v for v in values if _key(v) == top]
    mixed = [v for v in variants if not v.isupper()]
    return Counter(mixed or variants).most_common(1)[0][0]


def _spread(values):
    """'2026 ×3, 2024 ×1' when the labels disagree, else ''."""
    values = [v.strip() for v in values if v and v.strip()]
    counts = Counter(_key(v) for v in values)
    if len(counts) <= 1:
        return ""
    names = {}
    for v in values:
        names.setdefault(_key(v), v)
    return ", ".join(f"{names[k]} ×{n}" for k, n in counts.most_common())


def nfc(text):
    return unicodedata.normalize("NFC", text or "")


def _key(text):
    return re.sub(r"[^0-9a-zà-ỹđ]", "", nfc(text).lower())


def _tokens(text, split=r"[\s/,;()]+"):
    return {t for t in (_key(part) for part in re.split(split, nfc(text))) if t}


_MAKER_NOISE = {"co", "ltd", "inc", "corp", "corporation", "company", "gmbh", "ag", "sa", "llc", "limited", "group"}


def _same(a, b, field="maker"):
    if field == "model":
        if _key(a) and _key(a) == _key(b):
            return True
        ta, tb = _tokens(a), _tokens(b)
        return bool(ta and tb and (ta <= tb or tb <= ta))
    if field == "country":
        a, b = _key(a), _key(b)
        return bool(a and a == b)
    if _key(a) and _key(a) == _key(b):
        return True
    ta = _tokens(a, r"[^0-9a-zà-ỹđ]+") - _MAKER_NOISE
    tb = _tokens(b, r"[^0-9a-zà-ỹđ]+") - _MAKER_NOISE
    return bool(ta and tb and (ta <= tb or tb <= ta))


def _units(group):
    try:
        return max(0, int(float(group.get("units") or 0)))
    except (TypeError, ValueError):
        return 0


_XML_BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _xml_text(text):
    return _XML_BAD.sub(" ", nfc(str(text or "")))


FIELD_LABELS = {"model": "Model", "maker": "Hãng", "country": "Nước SX"}


def _resolve(field, doc_value, chips, ov):
    """Pick the value printed in the certificate and describe how it was decided (for the web-only Check column)."""
    doc_value = (doc_value or "").strip()
    images = [c.get(field) for c in chips]
    if field == "maker":
        doc_value = short_brand(doc_value)
        images = [short_brand(v) for v in images]
    image = _pick_variant(images)
    manual = (ov.get(field) or "").strip()
    check = {"field": FIELD_LABELS[field], "key": field, "doc": doc_value, "image": image, "multi": _spread(images)}
    if manual:
        return manual, {**check, "status": "manual", "value": manual}
    if field == "country" and image and doc_value:
        options = [o.strip() for o in re.split(r"[/;,]|\bhoặc\b", doc_value) if o.strip()]
        if len(options) > 1 and any(_same(image, o, field) for o in options):
            return image, {**check, "status": "match", "value": image}
    if image and doc_value and not _same(image, doc_value, field):
        decision = (ov.get("decide") or {}).get(field) or {}
        if decision.get("image") != image:
            decision = {}
        if decision.get("choice") == "doc" or (ov.get("keep_doc") and decision.get("choice") != "image"):
            return doc_value, {**check, "status": "kept", "value": doc_value}
        if decision.get("choice") == "image":
            return image, {**check, "status": "override", "value": image}
        return image, {**check, "status": "replaced", "value": image}
    if image and doc_value:
        value = doc_value if _key(image) == _key(doc_value) and image.isupper() else image
        return value, {**check, "status": "match", "value": value}
    if image:
        return image, {**check, "status": "image", "value": image}
    if doc_value:
        return doc_value, {**check, "status": "unverified" if chips else "doc", "value": doc_value}
    return "", {**check, "status": "missing", "value": ""}


def _conflict_warnings(where, checks):
    out = [
        f"{where}: {c['field']} đã thay theo tem “{c['image']}” (file yêu cầu ghi “{c['doc']}”) – bấm “Giữ theo yêu cầu” nếu file yêu cầu đúng."
        for c in checks if c.get("status") == "replaced"
    ]
    out += [
        f"{where}: các tem ghi {c['field']} khác nhau ({c['multi']}) – chứng thư chỉ ghi một giá trị “{c['value']}”, kiểm tra lại tem lệch."
        for c in checks if c.get("multi") and c.get("status") != "manual"
    ]
    return out


def _row_issues(checks, count=None, needed=None):
    """Short per-row problems for the web UI; the long sentences in `warnings` stay for the export confirmation."""
    out = []
    if count is not None and count != needed:
        diff = abs(needed - count)
        out.append({"level": "bad", "text": f"{'Thiếu' if count < needed else 'Thừa'} {_count(diff)} tem ({_count(count)}/{_count(needed)} SN)"})
    for c in checks:
        if c.get("status") == "replaced":
            out.append({"level": "warn", "text": f"{c['field']} đã thay theo tem – cần xác nhận"})
        if c.get("multi") and c.get("status") != "manual":
            out.append({"level": "warn", "text": f"{c['field']} các tem ghi khác nhau ({c['multi']}) – đang ghi “{c['value']}”"})
    return out


def _year(chips, ov):
    """One manufacturing year per row: a manual value, else the year most labels show."""
    manual = (ov.get("year") or "").strip()
    years = [c.get("year") for c in chips]
    if manual:
        return manual, {"field": "Năm SX", "key": "year", "status": "manual", "value": manual, "multi": ""}
    value = _pick_variant(years)
    return value, {"field": "Năm SX", "key": "year", "status": "image" if value else "missing", "value": value, "multi": _spread(years)}


def _count_warning(where, count, needed):
    if count < needed:
        return f"{where}: có {count}/{needed} SN – thiếu {needed - count} tem. Số tem có SN phải bằng số lượng: kiểm tra lại ảnh, hoặc tắt “có tem” nếu thiết bị này thật sự không có tem."
    return f"{where}: có {count}/{needed} SN – thừa {count - needed} tem so với số lượng, kiểm tra tem bị xếp nhầm dòng."


def _without_model(text, model):
    """Drop a "Model: X" phrase from a description when the model is already printed on its own line."""
    if not model:
        return text
    out = re.sub(r"(?i)\s*[;,]?\s*model\s*[:：]\s*[^;,()]+", lambda m: "" if _key(m.group(0)).endswith(_key(model)) else m.group(0), text or "")
    return out.strip(" ;,")


MAIN_MUC = [
    {"f": "model", "label": "Mã sản phẩm"},
    {"f": "ky_ma_hieu", "label": "Ký mã hiệu"},
    {"f": "sn", "label": "SN"},
    {"f": "year", "label": "Năm sản xuất"},
    {"f": "maker", "label": "Hãng sản xuất"},
    {"f": "chu_so_huu", "label": "Hãng, nước chủ sở hữu"},
    {"f": "country", "label": "Nước sản xuất"},
]
ACC_MUC = [
    {"f": "ky_ma_hieu", "label": "Ký mã hiệu"},
    {"f": "model", "label": "Model"},
    {"f": "sn", "label": "SN"},
    {"f": "year", "label": "Năm sản xuất"},
    {"f": "maker", "label": "Hãng"},
    {"f": "country", "label": "Nước sản xuất"},
]


def _field_lines(spec, values):
    lines = []
    for entry in spec:
        value = (values.get(entry["f"]) if entry.get("f") else entry.get("value")) or ""
        value = str(value).strip()
        if not value:
            continue
        label = (entry.get("label") or "").strip().rstrip(":")
        lines.append((f"{label}: {value}" if label else value, False))
    return lines


def _model_in(text):
    m = re.search(r"(?i)model\s*[:：]\s*([^;,()]+)", nfc(text or ""))
    return m.group(1).strip() if m else ""


def _ky_ma_hieu(ov, doc_value, chips, model=""):
    """Product code is only printed when there is no model; a code that is some label's SN is never a product code."""
    manual = (ov.get("ky_ma_hieu") or "").strip()
    if manual:
        return manual
    if (model or "").strip():
        return ""
    sns = {_key(c.get("sn")) for c in chips if c.get("sn")}
    return (doc_value or "").strip() or "; ".join(_uniq(c.get("ref") for c in chips if _key(c.get("ref")) not in sns))


def _owner(text):
    """"AMEDTEC Medizintechnik Aue GmbH, Germany" -> "AMEDTEC, Germany": the owner's brand plus its country."""
    text = nfc(text or "").strip()
    m = re.match(r"^(.*?)(\s*[/,;]\s*)([^/,;]+)$", text)
    if m and _is_country(m.group(3)):
        return f"{short_brand(m.group(1)) or m.group(1).strip()}{m.group(2)}{m.group(3).strip()}"
    return short_brand(text) or text


def _count(n):
    return int(n) if float(n).is_integer() else n


def build_preview(cert: dict) -> dict:
    info = {**DEFAULT_INFO, **(cert.get("info") or {})}
    chips = cert.get("chips") or {}
    groups = cert.get("groups") or []
    rows, warnings, general = [], [], []

    for index, group in enumerate(groups, start=1):
        item = group.get("item") or {}
        units = _units(group)
        overrides = group.get("overrides") or {}
        name = item.get("ten_hang") or item.get("model") or f"Danh mục {index}"
        if units <= 0:
            general.append(f"Danh mục {index:02d} ({name}): chưa nhập số máy.")

        main_ov = overrides.get("main") or {}
        main_chips = _row_chips(group, chips, "main")
        sns = _uniq(c.get("sn") for c in main_chips)
        if len(sns) != units:
            warnings.append(_count_warning(f"Danh mục {index:02d} ({name}) – máy chính", len(sns), units))
        model, c_model = _resolve("model", item.get("model"), main_chips, main_ov)
        maker, c_maker = _resolve("maker", item.get("hang_sx"), main_chips, main_ov)
        country, c_country = _resolve("country", item.get("nuoc_sx"), main_chips, main_ov)
        year, c_year = _year(main_chips, main_ov)
        checks = [c_model, c_maker, c_country, c_year, {"field": "SN", "status": "ok" if len(sns) == units else "count", "value": f"{len(sns)}/{units}"}]
        warnings.extend(_conflict_warnings(f"Danh mục {index:02d} ({name}) – máy chính", checks))

        lines = [(name, True)]
        main_spec = item.get("muc") or MAIN_MUC
        mo_ta = _strip_brand(item.get("mo_ta"))
        if any(m.get("f") == "model" for m in main_spec):
            mo_ta = _without_model(mo_ta, model)
        if mo_ta:
            lines.append((f"({mo_ta})", False))
        main_values = {
            "model": model,
            "ky_ma_hieu": _ky_ma_hieu(main_ov, item.get("ky_ma_hieu"), main_chips, model or _model_in(item.get("mo_ta"))),
            "sn": "; ".join(sns),
            "year": year,
            "maker": maker,
            "chu_so_huu": _owner(item.get("chu_so_huu")),
            "country": country,
        }
        lines.extend(_field_lines(main_spec, main_values))
        if item.get("phu_kien"):
            lines.append(((item.get("tieu_de_pk") or "").strip() or "Cung cấp bao gồm:", "italic"))
        rows.append({
            "kind": "main", "group_id": group.get("id"), "key": "main", "stt": f"{index:02d}", "lines": lines,
            "qty": _qty(units, item.get("don_vi") or "máy"), "formula": "", "checks": checks,
            "issues": _row_issues(checks, len(sns), units),
        })

        for acc_index, acc in enumerate(item.get("phu_kien") or [], start=1):
            acc = {**acc, "key": acc.get("key") or f"a{acc_index}"}
            ov = overrides.get(acc["key"]) or {}
            title = acc.get("ten", "")
            ghi_chu = _strip_brand(acc.get("ghi_chu"))
            if ghi_chu:
                title += f" ({ghi_chu})"
            acc_lines = [(title, False)] + [(t, False) for t in map(_strip_brand, acc.get("dong_them") or []) if t]
            per_unit = _count(float(acc.get("sl_moi_may") or 0))
            needed = _count(round(units * float(acc.get("sl_moi_may") or 0), 6))
            formula = f"{units} {item.get('don_vi') or 'máy'} × {per_unit}"
            if acc.get("cong_thuc"):
                formula += f" ({acc['cong_thuc']})"
            formula += f" = {needed}"
            checks, issues = [], []
            acc_chips = _row_chips(group, chips, acc["key"]) if acc.get("co_tem") else []
            values = {"ky_ma_hieu": _ky_ma_hieu(ov, acc.get("ky_ma_hieu"), acc_chips, acc.get("model"))}
            if acc.get("co_tem"):
                where = f"Danh mục {index:02d} ({name}) – {acc.get('ten', '').lstrip('- ')}"
                acc_model, c_model = _resolve("model", acc.get("model"), acc_chips, ov)
                acc_maker, c_maker = _resolve("maker", acc.get("hang"), acc_chips, ov)
                acc_country, c_country = _resolve("country", acc.get("nuoc"), acc_chips, ov)
                acc_year, c_year = _year(acc_chips, ov)
                count = len(_uniq(c.get("sn") for c in acc_chips))
                checks = [c_model, c_maker, c_country, c_year, {"field": "SN", "status": "ok" if count == needed else "count", "value": f"{count}/{needed}"}]
                warnings.extend(_conflict_warnings(where, checks))
                issues = _row_issues(checks, count, needed)
                values.update({
                    "ky_ma_hieu": _ky_ma_hieu(ov, acc.get("ky_ma_hieu"), acc_chips, acc_model),
                    "model": acc_model,
                    "sn": "; ".join(_uniq(c.get("sn") for c in acc_chips)),
                    "year": acc_year,
                    "maker": acc_maker,
                    "country": acc_country,
                })
                if count != needed:
                    warnings.append(_count_warning(where, count, needed))
            fields = set(acc.get("truong") or FIELD_ORDER) | {"ky_ma_hieu"}
            acc_lines.extend(_field_lines(acc.get("muc") or [m for m in ACC_MUC if m["f"] in fields], values))
            rows.append({
                "kind": "acc", "group_id": group.get("id"), "key": acc["key"], "stt": "", "lines": acc_lines,
                "qty": _qty(needed, acc.get("don_vi") or "cái"), "formula": formula, "checks": checks, "issues": issues,
            })

        tray = [chips[c] for c in group.get("tray") or [] if c in chips and (chips[c].get("sn") or "").strip()]
        if tray:
            general.append(f"Danh mục {index:02d} ({name}): còn {len(tray)} tem chưa phân loại, sẽ không đưa vào chứng thư.")

    general.extend(_duplicate_warnings(groups))
    general.extend(_duplicate_sn_warnings(groups, chips))
    warnings.extend(general)
    count_label = (info.get("so_luong") or "").strip() or _qty(len(groups), "danh mục")
    return {"info": info, "count_label": count_label, "rows": rows, "warnings": warnings, "general": general}


def _duplicate_sn_warnings(groups, chips):
    places = {}
    for index, group in enumerate(groups, start=1):
        item = group.get("item") or {}
        names = {"main": "máy chính"}
        names.update({a.get("key"): (a.get("ten") or "").lstrip("- ") for a in item.get("phu_kien") or []})
        for row_key in (group.get("cells") or {}):
            for unit, column in enumerate(((group.get("cells") or {}).get(row_key) or [])[: _units(group)], start=1):
                for chip_id in column:
                    sn = (chips.get(chip_id) or {}).get("sn") or ""
                    norm = re.sub(r"[^0-9A-Z]", "", sn.upper())
                    if norm:
                        places.setdefault(norm, []).append((sn, f"danh mục {index:02d} · {names.get(row_key, row_key)} · máy {unit}"))
    return [
        f"SN {spots[0][0]} xuất hiện {len(spots)} lần ({'; '.join(p for _, p in spots)}) – có thể là ảnh chụp trùng, giữ lại một chỗ đúng."
        for spots in places.values() if len(spots) > 1
    ]


def _duplicate_warnings(groups):
    out = []
    seen = {}
    for index, group in enumerate(groups, start=1):
        item = group.get("item") or {}
        ident = _key(item.get("model")) or _key(item.get("ten_hang"))
        if not ident:
            continue
        if ident in seen:
            out.append(
                f"Danh mục {seen[ident]:02d} và {index:02d} cùng máy chính “{item.get('model') or item.get('ten_hang')}” – "
                "có thể bị lặp, bấm “Xoá danh mục” ở dòng thừa nếu đúng là trùng."
            )
        else:
            seen[ident] = index
        main_name = _key(item.get("ten_hang"))
        names = {}
        for acc in item.get("phu_kien") or []:
            name = _key((acc.get("ten") or "").lstrip("- ")) + "|" + _key(acc.get("ghi_chu"))
            label = (acc.get("ten") or "").lstrip("- ")
            if main_name and _key(label) in (main_name, _key(item.get("model"))):
                out.append(f"Danh mục {index:02d}: thiết bị đi kèm “{label}” trùng tên máy chính – kiểm tra và xoá dòng nếu bị lặp.")
            if name in names:
                out.append(f"Danh mục {index:02d}: “{label}” xuất hiện 2 lần trong cấu hình – kiểm tra và xoá dòng thừa.")
            names[name] = True
    return out


# ---------- DOCX ----------

def _strip_ids(el):
    for node in el.iter():
        for attr in list(node.attrib):
            if attr.endswith("}paraId") or attr.endswith("}textId"):
                del node.attrib[attr]


def _strip_comments(el):
    for tag in ("w:commentRangeStart", "w:commentRangeEnd"):
        for node in el.iter(qn(tag)):
            node.getparent().remove(node)
    for ref in list(el.iter(qn("w:commentReference"))):
        run = ref.getparent()
        run.getparent().remove(run)


def _run_props(p):
    run = p.find(qn("w:r"))
    if run is not None and run.find(qn("w:rPr")) is not None:
        return copy.deepcopy(run.find(qn("w:rPr")))
    ppr = p.find(qn("w:pPr"))
    if ppr is not None and ppr.find(qn("w:rPr")) is not None:
        return copy.deepcopy(ppr.find(qn("w:rPr")))
    return None


def _set_bold(rpr, bold):
    for tag in ("w:b", "w:bCs"):
        for node in rpr.findall(qn(tag)):
            rpr.remove(node)
    if bold:
        anchor = rpr.find(qn("w:rFonts"))
        index = list(rpr).index(anchor) + 1 if anchor is not None else 0
        rpr.insert(index, rpr.makeelement(qn("w:bCs"), {}))
        rpr.insert(index, rpr.makeelement(qn("w:b"), {}))


def _make_paragraph(proto, text, style=None):
    """style: True = bold, False = regular, "italic", None = keep the prototype's formatting."""
    p = copy.deepcopy(proto)
    rpr = _run_props(proto)
    for child in list(p):
        if child.tag != qn("w:pPr"):
            p.remove(child)
    run = p.makeelement(qn("w:r"), {})
    if rpr is not None:
        if style is not None:
            _set_bold(rpr, style is True)
        if style == "italic":
            anchor = rpr.find(qn("w:rFonts"))
            index = list(rpr).index(anchor) + 1 if anchor is not None else 0
            rpr.insert(index, rpr.makeelement(qn("w:iCs"), {}))
            rpr.insert(index, rpr.makeelement(qn("w:i"), {}))
        run.append(rpr)
    t = run.makeelement(qn("w:t"), {})
    t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    t.text = _xml_text(text)
    run.append(t)
    p.append(run)
    return p


def _fill_cell(tc, lines):
    paragraphs = tc.findall(qn("w:p"))
    proto_first = paragraphs[0]
    proto_rest = paragraphs[1] if len(paragraphs) > 1 else paragraphs[0]
    for p in paragraphs:
        tc.remove(p)
    if not lines:
        lines = [("", None)]
    for i, (text, bold) in enumerate(lines):
        tc.append(_make_paragraph(proto_first if i == 0 else proto_rest, text, bold))


def _build_row(template_tr, row):
    tr = copy.deepcopy(template_tr)
    _strip_comments(tr)
    _strip_ids(tr)
    cells = tr.findall(qn("w:tc"))
    _fill_cell(cells[0], [(row["stt"], True if row["stt"] else None)])
    _fill_cell(cells[1], [(text, bold) for text, bold in row["lines"]])
    _fill_cell(cells[2], [(row["qty"], None)])
    return tr


def _set_paragraph(paragraph, text):
    text = _xml_text(text)
    runs = paragraph.runs
    if not runs:
        paragraph.add_run(text)
        return
    runs[0].text = text
    for run in runs[1:]:
        run._r.getparent().remove(run._r)


def _set_after_label(paragraph, label, value):
    """Keep the runs that make up `label` (and their formatting), replace the rest with `value`."""
    value = _xml_text(value)
    runs = paragraph.runs
    consumed, cut = 0, None
    for i, run in enumerate(runs):
        consumed += len(run.text)
        if consumed >= len(label):
            cut = i
            break
    if cut is None:
        _set_paragraph(paragraph, label + value)
        return
    overflow = consumed - len(label)
    head = runs[cut]
    value_props = runs[cut + 1]._r.find(qn("w:rPr")) if cut + 1 < len(runs) else head._r.find(qn("w:rPr"))
    if overflow:
        head.text = head.text[: len(head.text) - overflow]
        value_props = head._r.find(qn("w:rPr"))
    for run in runs[cut + 1 :]:
        run._r.getparent().remove(run._r)
    new_run = paragraph.add_run(value)
    if value_props is not None:
        new_run._r.insert(0, copy.deepcopy(value_props))


def _set_cell(cell, text):
    paragraphs = [p for p in cell.paragraphs if p.text.strip()] or cell.paragraphs
    _set_paragraph(paragraphs[0], text)
    for p in paragraphs[1:]:
        p._p.getparent().remove(p._p)


def _drop_comment_parts(doc):
    for rel_id, rel in list(doc.part.rels.items()):
        if "comments" in rel.reltype or rel.reltype.endswith("/people"):
            del doc.part.rels[rel_id]
    _strip_comments(doc.element.body)


def build_docx(cert: dict) -> bytes:
    preview = build_preview(cert)
    info = preview["info"]
    doc = Document(str(config.TEMPLATE_PATH))
    _drop_comment_parts(doc)

    for p in doc.paragraphs:
        text = p.text.strip()
        if text.startswith("Số:") and info["so"]:
            _set_after_label(p, p.text[: p.text.index(":") + 1] + " ", info["so"])
        elif text.startswith("Ngày:") and info["ngay"]:
            _set_after_label(p, p.text[: p.text.index(":") + 1] + " ", info["ngay"])
        elif text.startswith("Theo yêu cầu của"):
            company = info["cong_ty_yc"] or info["don_vi"]
            if company:
                rest = p.text[p.text.index(","):]
                _set_after_label(p, p.text[: p.text.index("Theo yêu cầu của") + len("Theo yêu cầu của ")], company + rest)
        elif text.startswith("Số lượng, chủng loại") and (info.get("de_muc_kq") or "").strip() not in ("", text):
            _set_paragraph(p, info["de_muc_kq"].strip())
        elif text.startswith("Bao bì:"):
            _set_after_label(p, p.text[: p.text.index(":") + 1] + " ", info["bao_bi"])
        elif "Tình trạng:" in text and len(text) > 20:
            _set_after_label(p, p.text[: p.text.index("Tình trạng:") + len("Tình trạng:")] + " ", info["tinh_trang"])

    tables = doc.tables
    general = {
        "Đơn vị yêu cầu": info["don_vi"],
        "Tên hàng": info["ten_hang"],
        "Số lượng": preview["count_label"],
        "Nội dung yêu cầu": info["noi_dung"],
        "Địa điểm giám định": info["dia_diem"],
        "Thời gian giám định": info["thoi_gian"],
    }
    for table in (tables[0], tables[2]):
        for row in table.rows:
            label = " ".join(c.text.strip() for c in row.cells[:-1]).strip()
            for key, value in general.items():
                if label.startswith(key) and value:
                    _set_cell(row.cells[-1], value)

    signature = tables[3].rows[0].cells
    for cell, name in ((signature[0], info["gdv"]), (signature[-1], info["giam_doc"])):
        if name:
            filled = [p for p in cell.paragraphs if p.text.strip()]
            if len(filled) >= 2:
                _set_paragraph(filled[-1], name)

    result = tables[1]
    trs = result._tbl.findall(qn("w:tr"))
    main_tpl, acc_tpl = copy.deepcopy(trs[1]), copy.deepcopy(trs[2])
    for tr in trs[1:]:
        result._tbl.remove(tr)
    for row in preview["rows"]:
        result._tbl.append(_build_row(main_tpl if row["kind"] == "main" else acc_tpl, row))

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()
