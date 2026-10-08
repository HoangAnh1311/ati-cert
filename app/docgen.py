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


