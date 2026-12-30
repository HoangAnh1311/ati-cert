import copy
import re
import unicodedata
from collections import Counter
from io import BytesIO

from docx import Document
from docx.oxml import parse_xml
from lxml import etree
from docx.oxml.ns import nsdecls, qn

from . import config, label_codes, verify, vision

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
    number = f"{int(n):02d}" if n.is_integer() else f"{n:g}".replace(".", ",")
    return f"{number} {unit}".strip()


def _facts(facts, chips):
    """Keep each verified REF/LOT observation together, even on mixed rows with serial-bearing labels."""
    shown = {f for c in chips for f, v in c.items() if isinstance(v, str) and v.strip()}
    reviewed = {k for k in ("ref", "lot") if any(c.get(k) and not _automatic(c, k) for c in chips)}
    out = []
    for fact in facts:
        paired = fact.get("ref") and fact.get("lot")
        kept = {f: v for f, v in fact.items() if f not in ("image", "sn", "src") and (paired or f not in reviewed) and
                (f in ("ref", "lot") or f not in shown) and isinstance(v, str) and v.strip()}
        if kept:
            out.append(kept)
    return out


def _acc_level(acc) -> int:
    """1 = direct part of the main device (no marker), 2 = "- " part of a part, 3 = "+ " part of that."""
    ten = (acc.get("ten") or "").lstrip()
    return 3 if ten.startswith("+") else 2 if ten.startswith(("-", "–")) else 1


def _row_chips(group, chips, row_key):
    """One copy per placement: rejecting a duplicate must not erase its first occurrence or edit saved data."""
    out = []
    for column in (group.get("cells") or {}).get(row_key, [])[: _units(group)]:
        placed = []
        for chip_id in column:
            chip = chips.get(chip_id)
            if chip and any((chip.get(f) or "").strip() for f in ("sn", "ref", "lot", "year", "model", "maker", "country")):
                placed.append(dict(chip))
        out.append(placed)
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
        f"{where} · {c['field']}: tem “{c['image']}”, hồ sơ “{c['doc']}”."
        for c in checks if c.get("status") == "replaced"
    ]
    out += [
        f"{where} · {c['field']}: các tem ghi khác nhau ({c['multi']})."
        for c in checks if c.get("multi") and c.get("status") != "manual"
    ]
    return out


def _row_issues(checks, count=None, needed=None):
    """Short per-row problems for the web UI; the long sentences in `warnings` stay for the export confirmation."""
    out = []
    if count is not None and count != needed:
        diff = abs(needed - count)
        out.append({"level": "bad", "text": f"{'Thiếu' if count < needed else 'Thừa'} {_count(diff)} SN ({_count(count)}/{_count(needed)} SN)"})
    for c in checks:
        if c.get("multi") and c.get("status") != "manual":
            out.append({"level": "warn", "text": f"{c['field']}: các tem ghi khác nhau ({c['multi']})"})
        elif c.get("status") == "replaced":
            out.append({"level": "warn", "text": f"{c['field']}: tem khác hồ sơ – cần xác nhận"})
    return out


def _sn_doc_issues(doc, sns):
    """Compare label serials with the ones written in the request (reviewer note, never printed)."""
    doc = [v for v in doc or [] if (v or "").strip()]
    if not doc or not sns:
        return []
    have, want = {_key(v) for v in sns}, {_key(v) for v in doc}
    missing = [v for v in doc if _key(v) not in have]
    extra = [v for v in sns if _key(v) not in want]
    out = []
    if missing:
        out.append({"level": "warn", "text": f"SN theo yêu cầu chưa thấy trên tem: {'; '.join(missing)}"})
    if extra:
        out.append({"level": "warn", "text": f"SN trên tem không có trong yêu cầu: {'; '.join(extra)}"})
    return out


def _doc_sns(part):
    return [v.strip() for v in part.get("sn_doc") or [] if isinstance(v, str) and v.strip()]


def _doc_slots(part):
    """A draft appendix's serials by unit position (sn_slots keeps the blank cells of unread units)."""
    return [(v or "").strip() for v in part.get("sn_slots") or []] or _doc_sns(part)


def _year(chips, ov, doc_value=""):
    """One manufacturing year per row: a manual value, else the year most labels show, else the one the file states."""
    manual = (ov.get("year") or "").strip()
    years = [c.get("year") for c in chips]
    if manual:
        return manual, {"field": "Năm SX", "key": "year", "status": "manual", "value": manual, "multi": ""}
    value = _pick_variant(years)
    doc_value = (doc_value or "").strip()
    if not value and doc_value:
        return doc_value, {"field": "Năm SX", "key": "year", "status": "unverified" if chips else "doc", "value": doc_value, "multi": "", "doc": doc_value}
    return value, {"field": "Năm SX", "key": "year", "status": "image" if value else "missing", "value": value, "multi": _spread(years)}


def _label_checks(part, seen, ov, sns, needed, checks, where, warnings):
    """A shared batch label is not a set of missing serials. Check counts only for serialized rows."""
    warnings.extend(_conflict_warnings(where, checks))
    if sns or _doc_sns(part):
        count = len(sns)
        checks.append({"field": "SN", "status": "ok" if count == needed else "count", "value": f"{count}/{needed}"})
        doc_issues = _sn_doc_issues(part.get("sn_doc"), sns)
        issues = _row_issues(checks, count, needed) + doc_issues
        if count != needed:
            warnings.append(f"{where}: có {count}/{needed} SN. Kiểm tra số sê-ri theo số lượng.")
        warnings.extend(f"{where}: {i['text']}." for i in doc_issues)
        return issues
    present = any(c.get(f) for c in [*seen, ov] for f in ("ref", "lot", "year", "model", "maker", "country"))
    present = present or any(part.get(k) for k in ("ref", "lot", "nam", "nam_sx"))
    checks.append({"field": "Tem", "status": "ok" if present else "missing"})
    issues = _row_issues(checks)
    if needed and not present:
        issues.append({"level": "warn", "text": "Chưa có thông tin từ tem"})
        warnings.append(f"{where}: chưa có thông tin từ tem.")
    return issues


def _without_model(text, model):
    """Drop a "Model: X" phrase from a description when the model is already printed on its own line."""
    if not model:
        return text
    out = re.sub(r"(?i)\s*[;,]?\s*model\s*[:：]\s*[^;,()]+", lambda m: "" if _key(m.group(0)).endswith(_key(model)) else m.group(0), text or "")
    return out.strip(" ;,")


MAIN_MUC = [
    {"f": "model", "label": "Mã sản phẩm"},
    {"f": "ky_ma_hieu", "label": "Ký mã hiệu"},
    {"f": "ref", "label": "REF"},
    {"f": "lot", "label": "LOT"},
    {"f": "sn", "label": "SN"},
    {"f": "year", "label": "Năm sản xuất"},
    {"f": "maker", "label": "Hãng sản xuất"},
    {"f": "chu_so_huu", "label": "Hãng, nước chủ sở hữu"},
    {"f": "country", "label": "Nước sản xuất"},
]
ACC_MUC = [
    {"f": "ky_ma_hieu", "label": "Ký mã hiệu"},
    {"f": "model", "label": "Model"},
    {"f": "ref", "label": "REF"},
    {"f": "lot", "label": "LOT"},
    {"f": "sn", "label": "SN"},
    {"f": "year", "label": "Năm sản xuất"},
    {"f": "maker", "label": "Hãng"},
    {"f": "country", "label": "Nước sản xuất"},
]


CODE_MUC = [{"f": "ref", "label": "REF"}, {"f": "lot", "label": "LOT"}]


def _with_codes(spec):
    """REF and LOT lines right after the model / product code line, also in specs copied from a request or the catalog."""
    existing = {e.get("f") for e in spec}
    if existing.intersection(("ref", "lot")):
        at = next(i for i, e in enumerate(spec) if e.get("f") in ("ref", "lot"))
        return spec[:at] + [m for m in CODE_MUC if m["f"] not in existing] + spec[at:]
    at = max((i + 1 for i, e in enumerate(spec) if e.get("f") in ("model", "ky_ma_hieu")), default=0)
    return spec[:at] + CODE_MUC + spec[at:]


def _automatic(label, key):
    """Moving a label or editing a different field does not confirm this value."""
    if label.get("src") == "manual" or label.get("userConfirmed") is True:
        return False
    original = label.get("ai0") or {}
    if key in original and _key(original[key]) != _key(label.get(key)):
        return False
    return label.get("src") == "ai" or bool(original or label.get("images")) or "codeProof" in label


def _proved(label, key):
    # Only the exact field/value checked against the photo may survive a save/reload.
    proof = label.get("codeProof")
    value = proof.get(key) if isinstance(proof, dict) else None
    return isinstance(value, str) and bool(_key(value)) and _key(value) == _key(label.get(key))


def _screen_codes(part, ov, labels, omitted):
    """Filter before field selection, pairing, serial counts and appendix placement, including old saved AI reads."""
    reserved = {_key(c.get(f)) for c in [part, ov, *labels] for f in ("model", "ky_ma_hieu")}
    reviewed_sns = {_key(sn) for sn in _doc_sns(part)}
    reviewed_sns.update(_key(c.get("sn")) for c in labels if c.get("sn") and not _automatic(c, "sn"))
    # Keep the original codes for conflict checks even if sync has already cleared one of the fields.
    originals = [{_key(source.get(f)) for source in (c, c.get("ai0") or {}) for f in ("ref", "lot")} for c in labels]
    raw_codes = set().union(*originals)
    for key in ("ref", "lot"):
        fixed = (ov.get(key) or "").strip() or (part.get(key) or "").strip()
        for c in labels:
            value = _key(c.get(key))
            # A manufacturer's printed REF can be the model used in the request.
            proof = c.get("codeProof")
            printed_ref = key == "ref" and isinstance(proof, dict) and proof.get("printed_ref") is True
            if c.get(key) and _automatic(c, key) and (
                    (value in reserved and not printed_ref) or value in reviewed_sns or not _proved(c, key)):
                c[key] = ""
                if not fixed:
                    omitted.add(key)
        if fixed:
            reserved.update(_key(v) for v in re.split(r"[;,\n]", fixed))
        reserved.update(_key(c.get(key)) for c in labels)

    for c, own_codes in zip(labels, originals):
        sn = _key(c.get("sn"))
        if not c.get("sn") or not _automatic(c, "sn"):
            continue
        # Legacy chips have no proof map. Keep ordinary serials, but not a one-character misread of the same label's REF.
        proof = c.get("codeProof")
        conflict = not sn or sn in reserved
        if not _proved(c, "sn") and sn not in reviewed_sns:
            conflict |= isinstance(proof, dict) and "sn" in proof
            conflict |= sn in raw_codes or any(len(code) >= 8 and verify._lev_at_most(sn, code, 1) for code in own_codes)
        if conflict:
            c["sn"] = ""
            omitted.add("sn")


def _label_rows(groups, chips):
    """Prepare only active placements. Prefer reviewed serials over automatic duplicates, even on a later row."""
    rows, serials = {}, {}
    for index, group in enumerate(groups, start=1):
        item = group.get("item") or {}
        parts = [("main", item)] + [(a.get("key") or f"a{i}", a) for i, a in enumerate(item.get("phu_kien") or [], 1)]
        for key, part in parts:
            columns = _row_chips(group, chips, key) if key == "main" or part.get("co_tem") else []
            placed = [c for col in columns for c in col]
            facts = [{**f, "src": "ai"} for f in (group.get("facts") or {}).get(key) or []
                     if isinstance(f, dict) and not (f.get("image") and any(f["image"] in (c.get("images") or []) for c in placed))]
            omitted = set()
            observations = [obs for c in placed for obs in c.get("_observations") or []]
            for obs in observations:
                obs.update(src="ai", codeProof={k: obs.get(k) for k in ("ref", "lot")})
            _screen_codes(part, (group.get("overrides") or {}).get(key) or {}, placed + facts + observations, omitted)
            rows[index, key] = columns, placed, facts, omitted
            for c in placed:
                sn = _key(c.get("sn"))
                if not sn:
                    continue
                rank = 2 if not _automatic(c, "sn") else int(_proved(c, "sn"))
                if sn in serials:
                    prev, old_rank, old_omitted, old_row = serials[sn]
                    if old_row == (index, key):
                        # Count the unit once while retaining every observed product/batch link.
                        c["_linked_sn"], c["sn"] = prev["sn"], ""
                        continue
                    if rank <= old_rank:
                        if rank < 2:
                            c["sn"] = ""
                            omitted.add("sn")
                        continue
                    prev["sn"] = ""
                    old_omitted.add("sn")
                serials[sn] = c, rank, omitted, (index, key)
    return rows


def _row_labels(row, where, warnings):
    columns, placed, facts, omitted = row
    issues = []
    if omitted:
        fields = ", ".join(k.upper() for k in ("ref", "lot", "sn") if k in omitted)
        text = f"Không in {fields} từ AI: thiếu căn cứ hoặc trùng mã – kiểm tra tem"
        warnings.append(f"{where}: {text}.")
        issues.append({"level": "warn", "text": text})
    seen = []
    for c in placed:
        serial = c.get("_linked_sn") or c.get("sn") or ""
        sources = c.get("_observations") or []
        if sources and serial and all(_automatic(c, k) for k in ("lot", "ref")):
            # A merged chip can contain photos of different branches of the same serial.
            seen.append({**c, "ref": "", "lot": "", "sn": ""})
            seen.extend({**obs, "sn": serial} for obs in sources)
        else:
            seen.append({**c, "sn": serial})
    return columns, placed, seen + _facts(facts, placed), issues


def _codes(ov, doc, chips, key):
    manual = (ov.get(key) or "").strip()
    if manual:
        return manual
    values = {}
    for v in _uniq(c.get(key) for c in chips):
        values.setdefault(_key(v), v)
    if (doc or "").strip():
        original = {_key(v): v.strip() for v in re.split(r"[;,\n]", doc) if v.strip()}
        if not original.keys() & values.keys():
            return doc.strip()
        values = {**values, **original}
    return "; ".join(values.values())


def _order_codes(values, seen, where, issues, warnings, entry=None, *, original=()):
    """Share one ordered block across preview, fresh exports and the draft editor."""
    totals = {k: values.get(k, "") for k in ("ref", "lot", "sn")}
    if entry is not None:
        totals["sn"] = entry["sns"]
    product = "ref" if totals["ref"] or not values.get("model") else "model"
    if product == "model":
        totals["model"] = values["model"]
    records = seen if any(c.get("sn") or c.get("ref") or c.get("lot") for c in seen) else original
    lines, problems = label_codes.label_lines(records, totals, product)
    for text in problems:
        issues.append({"level": "warn", "text": text})
        warnings.append(f"{where}: {text}")
    if entry is not None:
        # Keep the numbered serial cells unchanged for machine order and Word re-import.
        if any(sum(k == field for k, _ in lines) > 1 for field in ("LOT", "REF", "Model")):
            positions = {_key(sn): str(i) for i, sn in enumerate(entry["sns"], 1) if sn}
            legend = []
            branch = {}
            for field, value in lines:
                if field != "SN":
                    branch[field] = value
                elif branch and ("LOT" in branch or "REF" in branch):
                    numbers = [positions[_key(sn)] for sn in value.split("; ")]
                    title = " · ".join(f"{k}: {v}" for k, v in branch.items())
                    legend.append(f"{title} · STT: {', '.join(numbers)}")
            if legend:
                entry["lot_lines"] = legend
        lines = label_codes.label_lines(records, {**totals, "sn": ""}, product)[0] + [("SN", PHU_LUC_NOTE)]
    # The model is already printed at its template position.
    values["_code_lines"] = [(k, v) for k, v in lines if k != "Model"]


PHU_LUC_NOTE = "Xem phụ lục kèm theo"
PHU_LUC_MIN = 30


def needs_appendix(serials):
    """Decide per printed row, never by photo count or ordered quantity."""
    return len(_uniq(serials)) >= PHU_LUC_MIN


def _unit_slots(group, placed_columns, per_unit, fallback=()):
    """Serials in machine order: slot n of every row of a group belongs to machine n (main) or to machine n's parts, so a
    machine without a read serial leaves its own slot blank instead of shifting the next machine's serial up.
    fallback: a draft certificate's serials, listed in that order, used while no label of the row has been read."""
    per_unit = max(1, int(-(-float(per_unit or 0) // 1)))
    draft = (group.get("source") or {}).get("kind") == "draft"
    # A reviewed value explicitly entered in a second draft slot must survive a
    # round trip. It does not increase the distinct count or trigger an appendix.
    columns = [_uniq(c.get("sn") or (c.get("_linked_sn") if draft and not _automatic(c, "sn") else "")
                     for c in column) for column in placed_columns]
    columns += [[]] * (_units(group) - len(columns))
    fallback = list(fallback or [])
    if any(fallback) and not any(columns):
        total = max(_units(group) * per_unit, len(fallback))
        return (fallback + [""] * total)[:total]
    # An extra label in a single cell must not multiply every machine's slot count.
    return [sn for col in columns for sn in col + [""] * max(0, per_unit - len(col))]


def _appendix_entry(title, code, slots):
    """One block of the "APPENDIX SERIAL NUMBER" appendix: every unit gets a numbered cell, unread ones stay blank for the
    inspector to fill in by hand after the certificate is printed."""
    return {"title": title, "code": code, "sns": slots, "total": len(slots), "pairs": len(_SN_COLS) // 2}


def _code_line(values, main):
    order = ("ky_ma_hieu", "model", "ref") if main else ("ref", "ky_ma_hieu", "model")
    labels = {"ky_ma_hieu": "Ký mã hiệu", "model": "Model", "ref": "REF"}
    field = next((f for f in order if (values.get(f) or "").strip()), "")
    return f"{labels[field]}{' (máy chính)' if main else ''}: {values[field].strip()}" if field else ""


def _field_lines(spec, values):
    lines = []
    ordered = values.get("_code_lines") if values.get("lot") or values.get("ref") else None
    if values.get("sn") == PHU_LUC_NOTE and not any(m.get("f") == "sn" for m in spec):
        spec = [*spec, {"f": "sn", "label": "SN"}]
    emitted = False
    labels = {e["f"].upper(): e.get("label") or "" for e in spec if e.get("f") in ("ref", "lot", "sn")}
    for entry in spec:
        if ordered is not None and entry.get("f") in ("ref", "lot", "sn"):
            if not emitted:
                for key, value in ordered:
                    if key in labels:
                        label = labels[key].strip().rstrip(":")
                        lines.append((f"{label}: {value}" if label else value, False))
                emitted = True
            continue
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
    return (doc_value or "").strip()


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
    rows, warnings, general, appendix = [], [], [], []
    labels = _label_rows(groups, chips)

    for index, group in enumerate(groups, start=1):
        item = group.get("item") or {}
        units = _units(group)
        overrides = group.get("overrides") or {}
        # a draft certificate is the truth for the data: its serials / years print until labels are read
        draft = (group.get("source") or {}).get("kind") == "draft"
        name = item.get("ten_hang") or item.get("model") or f"Danh mục {index}"
        if units <= 0:
            general.append(f"Danh mục {index:02d} ({name}): chưa nhập số máy.")

        main_ov = overrides.get("main") or {}
        where = f"Danh mục {index:02d} ({name}) – máy chính"
        main_columns, main_chips, main_seen, code_issues = _row_labels(labels[index, "main"], where, warnings)
        sns = _uniq(c.get("sn") for c in main_chips)
        model, c_model = _resolve("model", item.get("model"), main_seen, main_ov)
        maker, c_maker = _resolve("maker", item.get("hang_sx"), main_seen, main_ov)
        country, c_country = _resolve("country", item.get("nuoc_sx"), main_seen, main_ov)
        year, c_year = _year(main_seen, main_ov, item.get("nam_sx"))
        checks = [c_model, c_maker, c_country, c_year]
        issues = _label_checks(item, main_seen, main_ov, sns, units, checks, where, warnings)

        lines = [(name, True)]
        main_spec = _with_codes(item.get("muc") or MAIN_MUC)
        mo_ta = _strip_brand(item.get("mo_ta"))
        if any(m.get("f") == "model" for m in main_spec):
            mo_ta = _without_model(mo_ta, model)
        if mo_ta:
            lines.append((f"({mo_ta})", False))
        main_values = {
            "model": model,
            "ky_ma_hieu": _ky_ma_hieu(main_ov, item.get("ky_ma_hieu"), main_seen, model or _model_in(item.get("mo_ta"))),
            "sn": "; ".join(sns or (_doc_sns(item) if draft else [])),
            "year": year,
            "maker": maker,
            "chu_so_huu": _owner(item.get("chu_so_huu")),
            "nhan_hieu": (item.get("nhan_hieu") or "").strip(),
            "country": country,
        }
        main_values["ref"] = _codes(main_ov, item.get("ref"), main_seen, "ref")
        main_values["lot"] = _codes(main_ov, item.get("lot"), main_seen, "lot")
        if not item.get("muc") and model and not main_values["ref"] and main_values["lot"]:
            main_spec = [dict(m, label="Model") if m.get("f") == "model" else m for m in main_spec]
        sub = 0
        main_appendix = None
        if main_ov.get("phu_luc") or needs_appendix(sns or (_doc_sns(item) if draft else [])):
            main_appendix = len(appendix)
            appendix.append(_appendix_entry(f"{index}. {name}: {_qty(units, item.get('don_vi') or 'máy')}", _code_line(main_values, True),
                                            _unit_slots(group, main_columns, 1, _doc_slots(item) if draft else ())))
            main_values["sn"] = PHU_LUC_NOTE
        _order_codes(main_values, main_seen, where, issues, warnings, appendix[main_appendix] if main_appendix is not None else None,
                     original=item.get("label_pairs") or [])
        lines.extend(_field_lines(main_spec, main_values))
        if item.get("phu_kien"):
            lines.append(((item.get("tieu_de_pk") or "").strip() or "Cung cấp bao gồm:", "italic"))
        rows.append({
            "kind": "main", "group_id": group.get("id"), "key": "main", "stt": f"{index:02d}", "lines": lines,
            "qty": _qty(units, item.get("don_vi") or "máy"), "formula": "", "checks": checks,
            "issues": issues + code_issues,
            "phu_luc": main_appendix is not None,
            "code_lines": main_values["_code_lines"],
            "values": {k: v for k, v in main_values.items() if not k.startswith("_")}, "appendix_index": main_appendix,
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
            where = f"Danh mục {index:02d} ({name}) – {acc.get('ten', '').lstrip('-+ ')}"
            acc_columns, acc_chips, acc_seen, code_issues = _row_labels(labels[index, acc["key"]], where, warnings)
            values = {"ky_ma_hieu": _ky_ma_hieu(ov, acc.get("ky_ma_hieu"), acc_seen, acc.get("model"))}
            if acc.get("co_tem"):
                acc_model, c_model = _resolve("model", acc.get("model"), acc_seen, ov)
                acc_maker, c_maker = _resolve("maker", acc.get("hang"), acc_seen, ov)
                acc_country, c_country = _resolve("country", acc.get("nuoc"), acc_seen, ov)
                acc_year, c_year = _year(acc_seen, ov, acc.get("nam"))
                acc_sns = _uniq(c.get("sn") for c in acc_chips)
                checks = [c_model, c_maker, c_country, c_year]
                issues = _label_checks(acc, acc_seen, ov, acc_sns, needed, checks, where, warnings)
                values.update({
                    "ky_ma_hieu": _ky_ma_hieu(ov, acc.get("ky_ma_hieu"), acc_seen, acc_model),
                    "model": acc_model,
                    "sn": "; ".join(acc_sns or (_doc_sns(acc) if draft else [])),
                    "year": acc_year,
                    "maker": acc_maker,
                    "country": acc_country,
                })
            elif draft:
                values.update({
                    "model": _resolve("model", acc.get("model"), [], ov)[0],
                    "sn": "; ".join(_doc_sns(acc)),
                    "year": _year([], ov, acc.get("nam"))[0],
                    "maker": _resolve("maker", acc.get("hang"), [], ov)[0],
                    "country": _resolve("country", acc.get("nuoc"), [], ov)[0],
                })
                values["ky_ma_hieu"] = _ky_ma_hieu(ov, acc.get("ky_ma_hieu"), [], values["model"])
            values["chu_so_huu"] = _owner(acc.get("chu_so_huu"))
            values["ref"] = _codes(ov, acc.get("ref"), acc_seen, "ref")
            values["lot"] = _codes(ov, acc.get("lot"), acc_seen, "lot")
            acc_appendix = None
            if acc.get("co_tem") and (ov.get("phu_luc") or needs_appendix(acc_sns or (_doc_sns(acc) if draft else []))):
                sub += 1
                acc_appendix = len(appendix)
                caption = f"{index}.{sub} {title.lstrip('-+– ').strip()}: {_qty(needed, acc.get('don_vi') or 'cái')}"
                appendix.append(_appendix_entry(caption, _code_line(values, False),
                                                _unit_slots(group, acc_columns, acc.get("sl_moi_may"), _doc_slots(acc) if draft else ())))
                values["sn"] = PHU_LUC_NOTE
            _order_codes(values, acc_seen, where, issues, warnings, appendix[acc_appendix] if acc_appendix is not None else None,
                         original=acc.get("label_pairs") or [])
            fields = set(acc.get("truong") or FIELD_ORDER) | {"ky_ma_hieu", "ref", "lot"}
            acc_lines.extend(_field_lines(_with_codes(acc.get("muc") or [m for m in ACC_MUC if m["f"] in fields]), values))
            following = (item.get("phu_kien") or [])[acc_index:acc_index + 1]
            if following and _acc_level(following[0]) > _acc_level(acc):
                acc_lines.append(((acc.get("tieu_de_pk") or "").strip() or "Cung cấp bao gồm:", "italic"))
            rows.append({
                "kind": "acc", "group_id": group.get("id"), "key": acc["key"], "stt": "", "lines": acc_lines,
                "qty": "" if not needed and not acc.get("don_vi") else _qty(needed, acc.get("don_vi") or "cái"), "formula": formula, "checks": checks, "issues": issues + code_issues,
                "phu_luc": acc_appendix is not None,
                "code_lines": values["_code_lines"],
                "values": {k: v for k, v in values.items() if not k.startswith("_")}, "appendix_index": acc_appendix,
            })

        tray = [chips[c] for c in group.get("tray") or [] if c in chips and any(chips[c].get(f) for f in ("sn", "ref", "lot", "year"))]
        if tray:
            general.append(f"Danh mục {index:02d} ({name}): còn {len(tray)} tem chưa phân loại, sẽ không đưa vào chứng thư.")

    general.extend(_duplicate_warnings(groups))
    general.extend(_duplicate_sn_warnings(groups, chips))
    warnings.extend(general)
    count_label = (info.get("so_luong") or "").strip() or _qty(len(groups), "danh mục")
    return {"info": info, "count_label": count_label, "rows": rows, "warnings": warnings, "general": general, "appendix": appendix}


def _duplicate_sn_warnings(groups, chips):
    places = {}
    for index, group in enumerate(groups, start=1):
        item = group.get("item") or {}
        names = {"main": "máy chính"}
        names.update({a.get("key"): (a.get("ten") or "").lstrip("-+ ") for a in item.get("phu_kien") or []})
        for row_key in (group.get("cells") or {}):
            for unit, column in enumerate(((group.get("cells") or {}).get(row_key) or [])[: _units(group)], start=1):
                for chip_id in column:
                    sn = (chips.get(chip_id) or {}).get("sn") or ""
                    norm = re.sub(r"[^0-9A-Z]", "", sn.upper())
                    if norm:
                        places.setdefault(norm, {}).setdefault((index, row_key), (sn, f"danh mục {index:02d} · {names.get(row_key, row_key)} · máy {unit}"))
    return [
        f"SN {spots[0][0]} xuất hiện {len(spots)} lần ({'; '.join(p for _, p in spots)}) – có thể là ảnh chụp trùng, giữ lại một chỗ đúng."
        for rows in places.values() if len(rows) > 1 for spots in [list(rows.values())]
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
            name = _key((acc.get("ten") or "").lstrip("-+ ")) + "|" + _key(acc.get("ghi_chu"))
            label = (acc.get("ten") or "").lstrip("-+ ")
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
    if rpr is None and style is not None:
        rpr = p.makeelement(qn("w:rPr"), {})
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

    if preview["appendix"]:
        _add_appendix(doc.element.body, preview["appendix"])
    for section in doc.sections:
        _page_total(section.footer._element)

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


# sample: four numbered serials per row, left to right, with a repeating header.
_ARIAL = '<w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial"/>'
_SN_COLS = (964, 1417, 992, 1417, 964, 1417, 964, 1417)


def _rpr(size=24, bold=False):
    return f'<w:rPr>{_ARIAL}{"<w:b/><w:bCs/>" if bold else ""}<w:color w:val="000000"/><w:sz w:val="{size}"/><w:szCs w:val="{size}"/><w:lang w:val="vi-VN"/></w:rPr>'


def _xp(text, size=24, bold=False, center=False, page_break=False, spaced=True):
    ppr = ("<w:pageBreakBefore/>" if page_break else "") + ('<w:spacing w:before="40" w:after="40"/>' if spaced else '<w:spacing w:after="0" w:line="240" w:lineRule="auto"/>') \
        + ('<w:jc w:val="center"/>' if center else "")
    run = f'<w:r>{_rpr(size, bold)}<w:t xml:space="preserve">{_esc(_xml_text(text))}</w:t></w:r>' if text else ""
    return parse_xml(f'<w:p {nsdecls("w")}><w:pPr>{ppr}{_rpr(size, bold)}</w:pPr>{run}</w:p>')


def _esc(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _sn_cell(width, text, bold=False):
    run = f'<w:r>{_rpr(24, bold)}<w:t xml:space="preserve">{_esc(_xml_text(text))}</w:t></w:r>' if text else ""
    return (f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/><w:vAlign w:val="bottom"/></w:tcPr>'
            f'<w:p><w:pPr><w:spacing w:after="0" w:line="240" w:lineRule="auto"/><w:jc w:val="center"/>{_rpr(24, bold)}</w:pPr>{run}</w:p></w:tc>')


def _sn_table(sns, total):
    head = "".join(_sn_cell(w, "STT" if i % 2 == 0 else "Serial", True) for i, w in enumerate(_SN_COLS))
    rows = [f"<w:tr><w:trPr><w:tblHeader/></w:trPr>{head}</w:tr>"]
    pairs = len(_SN_COLS) // 2
    for start in range(0, total, pairs):
        cells = ""
        for k, n in enumerate(range(start, start + pairs)):
            stt = str(n + 1) if n < total else ""
            cells += _sn_cell(_SN_COLS[2 * k], stt) + _sn_cell(_SN_COLS[2 * k + 1], sns[n] if n < len(sns) else "")
        rows.append(f"<w:tr>{cells}</w:tr>")
    grid = "".join(f'<w:gridCol w:w="{w}"/>' for w in _SN_COLS)
    borders = "".join(f'<w:{side} w:val="single" w:sz="4" w:space="0" w:color="auto"/>' for side in ("top", "left", "bottom", "right", "insideH", "insideV"))
    return parse_xml(f'<w:tbl {nsdecls("w")}><w:tblPr><w:tblW w:w="{sum(_SN_COLS)}" w:type="dxa"/><w:tblInd w:w="91" w:type="dxa"/>'
                     f'<w:tblBorders>{borders}</w:tblBorders><w:tblLayout w:type="fixed"/></w:tblPr><w:tblGrid>{grid}</w:tblGrid>{"".join(rows)}</w:tbl>')


def _page_total(footer):
    """Template footer reads 'PAGE / 3' with a typed total; make the total a NUMPAGES field."""
    for p in footer.iter(qn("w:p")):
        if not any("PAGE" in (t.text or "") for t in p.iter(qn("w:instrText"))):
            continue
        texts = [t for t in p.iter(qn("w:t"))]
        slash = next((i for i, t in enumerate(texts) if t.text.strip() == "/"), None)
        if slash is None:
            continue
        total = next((t for t in texts[slash + 1:] if t.text.strip().isdigit()), None)
        if total is None:
            continue
        run = total.getparent()
        rpr = run.find(qn("w:rPr"))
        rpr = etree.tostring(rpr).decode() if rpr is not None else ""
        field = [parse_xml(f'<w:r {nsdecls("w")}>{rpr}{inner}</w:r>') for inner in (
            '<w:fldChar w:fldCharType="begin"/>', '<w:instrText xml:space="preserve"> NUMPAGES </w:instrText>',
            '<w:fldChar w:fldCharType="separate"/>', f'<w:t>{total.text.strip()}</w:t>', '<w:fldChar w:fldCharType="end"/>')]
        for el in field:
            run.addprevious(el)
        run.getparent().remove(run)


def _add_appendix(body, appendix, *, heading=True, before=None):
    anchor = before if before is not None else body.find(qn("w:sectPr"))
    parts = [_xp("PHỤ LỤC SERIAL NUMBER", size=32, bold=True, center=True, page_break=True, spaced=False), _xp("")] if heading else []
    for entry in appendix:
        parts.append(_xp(entry["title"], bold=True))
        if entry["code"]:
            parts.append(_xp(entry["code"]))
        for line in entry.get("lot_lines") or []:
            parts.append(_xp(line))
        parts.append(_sn_table(entry["sns"], entry["total"]))
        parts.append(_xp(""))
    for el in parts:
        if anchor is not None:
            anchor.addprevious(el)
        else:
            body.append(el)
