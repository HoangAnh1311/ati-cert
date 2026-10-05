"""Ground the vision model's answer in what is actually printed on the photo.

A vision LLM will happily invent a plausible label for a wide shot of a crate, and treats any
long number as a serial. An independent OCR pass (RapidOCR, CPU) is used as evidence:
  * the label text the model returns must largely appear in the OCR text, otherwise it is invented;
  * the serial number must appear in the OCR text and sit after a serial-number marker
    (SN, S/N, Serial, SER, (21), N°, a bare "No."), never after LOT / REF / P/N / PO / package markers;
  * shipping / logistics labels are not equipment labels;
  * a label needs a serial number plus a model (or a product code / REF when no model is printed).
"""
import asyncio
import io
import logging
import re
from typing import Optional

from PIL import Image

log = logging.getLogger("gskt")

_engine = None
_gate = asyncio.Semaphore(4)

SN_MARKER = re.compile(
    r"(?i)(?:\bS\s*/\s*N\b|\bSN\b|\bS\.N\.?|\bSERIAL|\bSER\b|\bSERIE\b|\bSÉRIE\b|\bSERIEN|\bSERIENNUMMER\b|\bNUMERO DE SERIE\b|"
    r"\bSERIAL\s*#|\bSERVICE\s*TAG\b|\(21\)|N°|Nº|№|\bN[UÚ]MERO DE S[EÉ]RIE\b|\bSNO\b|\bS\.\s*NO\b|"
    r"製造番号|製造號碼|製造NO|序列号|序列號|出厂编号|出廠編號|机号|機番|シリアル|제조번호|일련번호|시리얼)"
)
BARE_NO = re.compile(r"(?i)^\s*(?:NO|N0)\s*[.:#]?\s*$")
NOT_SN_MARKER = re.compile(
    r"(?i)(\bLOT\b|\bBATCH\b|\bREF\b|\bCAT\b|\bP\s*/\s*N\b|\bP\s*/\s*T\b|\bPART\b|\bPO\b|\bP\.O\.|\bORDER\b|\bMODEL\b|\bTYPE\b|\bBOARD\b|"
    r"\bPKG\b|\bCONT\b|\bPRO\b|\bAWB\b|\bHAWB\b|\bMAWB\b|\bINVOICE\b|\bTRACKING\b|\bUDI\b|\(01\)|\(10\)|\(11\)|\(17\)|\bQTY\b|\bGTIN\b|\bCASE\b)"
)
SHIPPING_WORDS = re.compile(
    r"(?i)\b(HAWB|MAWB|AWB|CONSIGNEE|SHIPPER|SHIP TO|SHIP FROM|DESTINATION|DEST|PALLET|PKG|CONT|BULTOS|CAJAS|CARGA|"
    r"FREIGHT|TRACKING|PRO\s*#|GROSS WEIGHT|NET WEIGHT|G\.W|N\.W|S\.MARKS|SHIPPING MARK|CARTON|LAGERADRESSE|FRAGT|"
    r"PO#|PO NO|PACKING LIST|INVOICE|\d+\s*(?:OF|DE|/)\s*\d+\s*(?:CAJAS|BOXES|PKGS|CTNS))\b"
)

MIN_LABEL_CHARS = 12
GS1 = re.compile(r"\((\d{2,4})\)\s*([0-9A-Za-z][^()\s]*)")
LOOKALIKE = str.maketrans({"O": "0", "D": "0", "Q": "0", "I": "1", "L": "1", "S": "5", "B": "8", "Z": "2", "G": "6"})


def _norm(text: str) -> str:
    return re.sub(r"[^0-9A-Z]", "", (text or "").upper())


def _lev_at_most(a: str, b: str, limit: int) -> bool:
    if abs(len(a) - len(b)) > limit:
        return False
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        if min(cur) > limit:
            return False
        prev = cur
    return prev[-1] <= limit


def _engine_get():
    global _engine
    if _engine is None:
        from rapidocr_onnxruntime import RapidOCR
        _engine = RapidOCR()
    return _engine


def _jpeg(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=92)
    return buf.getvalue()


def _ocr(jpeg: bytes, rotate: int = 0) -> tuple[list[str], list, Optional[Image.Image], list[float]]:
    """OCR lines, their boxes, the (rotated) image they refer to, and the line scores."""
    im = Image.open(io.BytesIO(jpeg)).convert("RGB")
    if rotate:
        im = im.rotate(rotate, expand=True)
    result, _ = _engine_get()(_jpeg(im) if rotate else jpeg)
    result = result or []
    return [r[1] for r in result], [r[0] for r in result], im, [float(r[2]) for r in result]


def _bands(jpeg: bytes) -> list[tuple]:
    """OCR of 3 overlapping horizontal bands at 2×: the detector downsizes wide images and loses long thin lines (GS1 text)."""
    im = Image.open(io.BytesIO(jpeg)).convert("RGB")
    h = im.height
    views = []
    for top in (0, h // 3, h // 2):
        crop = im.crop((0, top, im.width, min(h, top + h // 2)))
        crop = crop.resize((crop.width * 2, crop.height * 2))
        result, _ = _engine_get()(_jpeg(crop))
        result = result or []
        views.append(([r[1] for r in result], [r[0] for r in result], crop, [float(r[2]) for r in result]))
    return views


def _ocr_lines(jpeg: bytes, rotate: int = 0) -> list[str]:
    return _ocr(jpeg, rotate)[0]


def _marker_near_box(im: Image.Image, box) -> Optional[bool]:
    """Re-read the strip left of and the line above a value: markers printed in boxes or inverted are often missed by full-page OCR."""
    xs = [p[0] for p in box]
    ys = [p[1] for p in box]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    h = max(8.0, y1 - y0)
    regions = [(x0 - 5 * h, y0 - 0.4 * h, x0 + 2, y1 + 0.4 * h), (x0 - 2 * h, y0 - 1.6 * h, x1, y0 + 2)]
    for a, b, c, d in regions:
        a, b = max(0, int(a)), max(0, int(b))
        c, d = min(im.width, int(c)), min(im.height, int(d))
        if c - a < 6 or d - b < 6:
            continue
        crop = im.crop((a, b, c, d))
        crop = crop.resize((crop.width * 3, crop.height * 3))
        result, _ = _engine_get()(_jpeg(crop))
        text = " ".join(r[1] for r in result or [])
        verdict = _marker_verdict(text)
        if verdict is None and BARE_NO.match(text):
            verdict = True
        if verdict is not None:
            return verdict
    return None


def _find(value: str, lines: list[str]) -> Optional[tuple[int, int]]:
    """(line index, char offset in the normalized line) where value occurs, allowing one OCR slip for long values,
    then once more with look-alike characters (O/0, I/1, S/5…) folded."""
    target = _norm(value)
    norms = [_norm(line) for line in lines]
    hit = _find_norm(target, norms)
    if hit is None and len(target) >= 4:
        hit = _find_norm(target.translate(LOOKALIKE), [n.translate(LOOKALIKE) for n in norms])
    return hit


def _find_norm(target: str, norms: list[str]) -> Optional[tuple[int, int]]:
    if not target:
        return None
    limit = 1 if len(target) >= 6 else 0
    for i, norm in enumerate(norms):
        pos = norm.find(target)
        if pos >= 0:
            return i, pos
        if limit:
            for k in range(0, max(1, len(norm) - len(target) + 2)):
                for size in (len(target) - 1, len(target), len(target) + 1):
                    if size > 0 and k + size <= len(norm) and _lev_at_most(target, norm[k:k + size], limit):
                        return i, k
    return None


def _printed_prefix(value: str, lines: list[str]) -> Optional[tuple[int, int, str]]:
    """A printed code that is the start of value: the model glued a nearby code (REV A02, a date) onto the serial."""
    target = _norm(value)
    best = None
    for i, line in enumerate(lines):
        for m in re.finditer(r"[0-9A-Za-z][0-9A-Za-z./-]*[0-9A-Za-z]", line):
            token = _norm(m.group(0))
            if len(token) >= max(6, 0.6 * len(target)) and len(token) < len(target) and target.startswith(token):
                if best is None or len(token) > len(_norm(best[2])):
                    best = (i, len(_norm(line[:m.start()])), m.group(0))
    return best


def _prefix_before(line: str, norm_offset: int) -> str:
    """The raw text of a line before the character that starts the normalized match."""
    count = 0
    for idx, ch in enumerate(line):
        if re.match(r"[0-9A-Za-z]", ch):
            if count == norm_offset:
                return line[:idx]
            count += 1
    return line


def _marker_verdict(text: str) -> Optional[bool]:
    """True if the nearest marker in text (reading right to left) is a serial marker, False if it is another code's marker."""
    good = [m.end() for m in SN_MARKER.finditer(text)]
    bad = [m.end() for m in NOT_SN_MARKER.finditer(text)]
    if not good and not bad:
        return None
    return max(good, default=-1) > max(bad, default=-1)


def _line_above(boxes: list, i: int) -> Optional[int]:
    """The OCR line printed directly above line i in the same column (not merely the previous line in reading order)."""
    if i >= len(boxes):
        return None
    xs = [p[0] for p in boxes[i]]
    ys = [p[1] for p in boxes[i]]
    x0, x1, top = min(xs), max(xs), min(ys)
    h = max(8.0, max(ys) - top)
    best, best_gap = None, None
    for j, box in enumerate(boxes):
        if j == i:
            continue
        bx = [p[0] for p in box]
        by = [p[1] for p in box]
        gap = top - max(by)
        overlap = min(x1, max(bx)) - max(x0, min(bx))
        if -0.3 * h <= gap <= 2.5 * h and overlap > 0.3 * min(x1 - x0, max(bx) - min(bx)):
            if best_gap is None or gap < best_gap:
                best, best_gap = j, gap
    return best


def _ai_marker(text: str, sn: str) -> bool:
    """The vision transcript prints a serial marker right before the SN on the same line ("S/N: 607NT...")."""
    target = _norm(sn)
    for line in re.split(r"[\n|]", text or ""):
        pos = _norm(line).find(target)
        if target and pos >= 0 and _marker_verdict(_prefix_before(line, pos)[-30:]):
            return True
    return False


def _sn_marker_ok(lines: list[str], boxes: list, im: Optional[Image.Image], hit: tuple[int, int]) -> Optional[bool]:
    """True/False when OCR shows which marker precedes the SN, None when OCR shows no marker at all."""
    i, offset = hit
    before = _prefix_before(lines[i], offset)
    verdict = _marker_verdict(before)
    if verdict is None and BARE_NO.match(before):
        verdict = True
    if verdict is None and not before.strip():
        above = _line_above(boxes, i)
        prev = lines[above] if above is not None else ""
        verdict = True if BARE_NO.match(prev) else _marker_verdict(prev[-40:])
    if verdict is None and im is not None and i < len(boxes):
        verdict = _marker_near_box(im, boxes[i])
    return verdict


def _text_support(model_text: str, ocr_text: str) -> float:
    tokens = {_norm(t) for t in re.findall(r"[0-9A-Za-zÀ-ỹ][0-9A-Za-zÀ-ỹ./-]{3,}", model_text or "")}
    tokens = {t for t in tokens if len(t) >= 4}
    if not tokens:
        return 1.0
    hay = _norm(ocr_text)
    return sum(1 for t in tokens if t in hay) / len(tokens)


def _is_shipping(text: str) -> bool:
    return len(set(m.group(0).upper() for m in SHIPPING_WORDS.finditer(text or ""))) >= 2


async def _marker_check(view, hit) -> Optional[bool]:
    async with _gate:
        return await asyncio.to_thread(_sn_marker_ok, view[0], view[1], view[2], hit)


def gs1(text: str) -> dict:
    """GS1 human-readable fields {AI: value}: "(01)0888…(11)240515(21)4712" -> {"01": "0888…", "11": "240515", "21": "4712"}."""
    return {ai: value for ai, value in GS1.findall(text or "")}


def gs1_fix(result: dict, text: str) -> dict:
    """In GS1 the serial is (21), never (01) GTIN, (10) LOT, (11)/(17) dates or any other AI value."""
    fields = gs1(text)
    if not fields:
        return result
    out = dict(result)
    marker = re.match(r"\s*\((\d{2,4})\)", out.get("sn_marker") or "")
    other = {_norm(v) for k, v in fields.items() if k != "21"}
    if out.get("sn") and (_norm(out["sn"]) in other or (marker and marker.group(1) != "21")):
        out["sn"] = fields.get("21", "")
        out["sn_marker"] = "(21)" if out["sn"] else ""
        out["sn_list"] = []
    if fields.get("21") and _norm(out.get("ref")) == _norm(fields["21"]):
        out["ref"] = ""
    date = re.fullmatch(r"(\d{2})(\d{2})\d{2}", fields.get("11", ""))
    if date and 1 <= int(date.group(2)) <= 12:
        out["mfg_date"], out["year"] = date.group(0), "20" + date.group(1)
    return out


def split_sns(text: str) -> list[str]:
    """Several serials of one box ("21A0011 21A0012", "…678, …679"): only same-length tokens of 6+ chars, so a spaced
    serial ("3601 2400 8755") stays one."""
    parts = [p for p in re.split(r"[,;\s]+", (text or "").strip(" ;,.")) if p]
    if len(parts) >= 2 and all(len(_norm(p)) >= 6 for p in parts) and len({len(_norm(p)) for p in parts}) == 1:
        return parts
    return []


def _split_by_ocr(sn: str, lines: list[str]) -> list[str]:
    """The model glued a printed list of serials into one value."""
    target = _norm(sn)
    for line in lines:
        tokens = [t for t in re.split(r"[\s,;]+", re.sub(r"^.*?[:：]", "", line)) if _norm(t)]
        for a in range(len(tokens)):
            for b in range(a + 2, len(tokens) + 1):
                if "".join(_norm(t) for t in tokens[a:b]) == target and split_sns(" ".join(tokens[a:b])):
                    return tokens[a:b]
    return []


def _lookalike(sn: str, view, hit) -> tuple[str, str, Optional[float]]:
    """Printed source wins over the model on look-alike characters (O/0, I/1, S/5…) when OCR is confident about that line."""
    i, pos = hit
    target = _norm(sn)
    printed = _norm(view[0][i])[pos:pos + len(target)]
    if printed == target or printed.translate(LOOKALIKE) != target.translate(LOOKALIKE):
        return sn, "", None
    if view[3][i] >= 0.9:
        chars = iter(printed)
        fixed = "".join(next(chars) if re.match(r"[0-9A-Za-z]", c) else c for c in sn)
        return fixed, f"SN theo chữ in trên tem (O/0, I/1…), AI đọc {sn}", None
    return sn, f"OCR đọc SN là {printed} (ký tự dễ nhầm O/0, I/1…) – kiểm tra lại ảnh", 0.55


async def _locate(value: str, jpeg: bytes, cache: dict):
    """The OCR view where value is printed and its position: upright, then 2× bands, then rotated 90/270."""
    for key in (0, "bands", 90, 270):
        if key not in cache:
            async with _gate:
                cache[key] = await asyncio.to_thread(_bands, jpeg) if key == "bands" else [await asyncio.to_thread(_ocr, jpeg, key)]
        for view in cache[key]:
            hit = _find(value, view[0])
            if hit:
                return view, hit
    return cache[0][0], None


async def _ground_sn(sn: str, result: dict, jpeg: bytes, cache: dict) -> tuple[str, str, str, Optional[float], Optional[bool]]:
    """(value, note, dropped value, confidence cap, verdict): verdict True kept, False rejected,
    None printed but no marker seen (rejected alone, kept as a sibling of a marked serial)."""
    view, hit = await _locate(sn, jpeg, cache)
    if not hit:
        base = cache[0][0]
        part = _printed_prefix(sn, base[0])
        if part and await _marker_check(base, part[:2]):
            return part[2], f"SN AI đọc thừa “{_norm(sn)[len(_norm(part[2])):]}” (mã in gần đó) – đã lấy đúng theo tem: {part[2]}", "", 0.7, True
        return "", f"Bỏ SN {sn}: không thấy số này trên ảnh", "", None, False
    verdict = await _marker_check(view, hit)
    no_marker = f"Bỏ SN {sn}: không có ký hiệu số series (SN, S/N, Serial, (21)…) đứng trước"
    if verdict is False:
        return "", no_marker, sn, None, False
    value, note, cap = _lookalike(sn, view, hit)
    if verdict is None:
        if not _ai_marker(result.get("text", ""), sn):
            return value, no_marker, sn, cap, None
        note = "; ".join(filter(None, [note, "Ảnh mờ/nhỏ: OCR không đọc rõ ký hiệu S/N, AI đọc thấy – kiểm tra lại ảnh"]))
        cap = min(cap or 1.0, 0.55)
    return value, note, "", cap, True


def _drop(result: dict, photo: str, note: str) -> dict:
    return {**result, "kind": "none", "photo": photo, "sn": "", "sn_list": [], "model": "", "ref": "", "product": "", "year": "",
            "mfg_date": "", "maker": "", "country": "", "confidence": 0.0, "check": note}


async def ground(result: dict, jpeg: bytes) -> dict:
    """Return the vision result corrected by OCR evidence (adds a short 'check' note when something was removed)."""
    sn = result.get("sn") or ""
    if result.get("photo", "tem") != "tem" or (result.get("kind") == "none" and not sn):
        return result
    if result.get("kind") == "none":
        result = {**result, "kind": "other"}
    async with _gate:
        try:
            base = await asyncio.to_thread(_ocr, jpeg)
        except Exception:
            log.exception("OCR failed, keeping vision result unverified")
            return result
    lines = base[0]
    ocr_text = "\n".join(lines)
    if len(_norm(ocr_text)) < MIN_LABEL_CHARS:
        return _drop(result, "thiet_bi", "Không đọc được chữ nào trên ảnh – không phải ảnh tem")
    if _is_shipping(ocr_text) or _is_shipping(result.get("text", "")):
        return _drop(result, "van_chuyen", "Tem vận chuyển / kiện hàng – không phải tem thiết bị")
    support = _text_support(result.get("text", ""), ocr_text)
    if support < 0.3:
        return _drop(result, "khac", f"Chữ AI đọc không khớp chữ thật trên ảnh ({support:.0%}) – bỏ để tránh tem bịa")

    result = gs1_fix(result, ocr_text)
    sn = result.get("sn") or ""
    sns = [s for s in result.get("sn_list") or [] if s] or _split_by_ocr(sn, lines) or ([sn] if sn else [])
    cache = {0: [base]}
    checks = [await _ground_sn(s, result, jpeg, cache) for s in sns]
    marked = any(c[4] for c in checks)
    notes, kept, dropped = [], [], ""
    for value, note, drop, cap, verdict in checks:
        if verdict or (verdict is None and marked):
            kept.append(value)
            if cap is not None:
                result = {**result, "confidence": min(float(result.get("confidence") or 0), cap)}
            if verdict and note:
                notes.append(note)
        else:
            dropped = dropped or drop
            notes.append(note)
    if not kept:
        notes.append("Tem không có ký hiệu số series – không tính là tem")
        return {**result, "kind": "none", "photo": "khong_sn", "sn": "", "sn_list": [], "dropped_sn": dropped, "check": "; ".join(notes)}
    seen = [line for views in cache.values() for view in views for line in view[0]]
    for field in ("model", "ref"):
        value = result.get(field) or ""
        if value and _norm(value) and not _find(value, seen) and _text_support(value, "\n".join(seen)) < 0.5:
            notes.append(f"Bỏ {field} {value}: không thấy trên ảnh")
            result = {**result, field: ""}
    if not (result.get("model") or "").strip() and not (result.get("ref") or "").strip():
        notes.append("Tem không có model hay ký mã hiệu – không tính là tem")
        return {**result, "kind": "none", "photo": "khong_model", "sn": "", "sn_list": [], "check": "; ".join(notes)}
    out = {**result, "sn": kept[0], "sn_list": kept if len(kept) > 1 else []}
    if notes:
        out["check"] = "; ".join(notes)
    return out
