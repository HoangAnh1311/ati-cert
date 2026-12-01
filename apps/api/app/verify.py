"""Check the vision model's answer against itself and the request before it counts as a label.

The model is the only reader. The checks use its own transcript ("text") and fields:
  * the serial must sit after a serial-number marker in the transcript (SN, S/N, Serial, SER, (21), N°, a bare "No."),
    never after LOT / REF / P/N / PO / package markers; a serial the transcript omits needs the model's sn_marker;
  * filler serials (1234567890, 000000) and shipping / logistics labels are rejected;
  * a model / REF the transcript never shows (and the request does not list) was inferred, not read;
  * a label needs a serial number plus a model (or a product code / REF when no model is printed).
The RapidOCR helpers below are kept for the benchmarks in bench/; production grounding does not call them.
"""
import asyncio
import io
import logging
import re
import time
from typing import Iterable, Optional

from PIL import Image

log = logging.getLogger("gskt")

_engine = None
_gate = asyncio.Semaphore(4)

SN_MARKER = re.compile(
    r"(?i)(?:\bS\s*/\s*N[O0]?\b|\bSN\b|\bS\.N\.?|\bSERIAL|\bSER\b|\bSERIE\b|\bSÉRIE\b|\bSERIEN|\bSERIENNUMMER\b|\bNUMERO DE SERIE\b|"
    r"\bSERIAL\s*#|\bSERVICE\s*TAG\b|\bST\s*[:：#]|\(21\)|N°|Nº|№|\bN[UÚ]MERO DE S[EÉ]RIE\b|\bSNO\b|\bS\.\s*NO\b|"
    r"製造番号|製造號碼|製造NO|序列号|序列號|出厂编号|出廠編號|机号|機番|シリアル|제조번호|일련번호|시리얼)"
)
BARE_NO = re.compile(r"(?i)^\s*(?:NO|N0)\s*[.:#]?\s*$")
NOT_SN_MARKER = re.compile(
    r"(?i)(\bLOT\b|\bBATCH\b|\bREF\b|\bCAT\b|\bP\s*/\s*N\b|\bP\s*/\s*T\b|\bPART\b|\bPO\b|\bP\.O\.|\bORDER\b|\bMODEL\b|\bTYPE\b|\bBOARD\b|"
    r"\bPKG\b|\bCONT\b|\bPRO\b|\bAWB\b|\bHAWB\b|\bMAWB\b|\bINVOICE\b|\bTRACKING\b|\bUDI\b|\(01\)|\(10\)|\(11\)|\(17\)|\bQTY\b|\bGTIN\b|\bCASE\b|\bEX\s*[:：]|\bEXPRESS\b)"
)
SHIPPING_WORDS = re.compile(
    r"(?i)\b(HAWB|MAWB|AWB|CONSIGNEE|SHIPPER|SHIP TO|SHIP FROM|DESTINATION|DEST|PALLET|PKG|CONT|BULTOS|CAJAS|CARGA|"
    r"FREIGHT|TRACKING|PRO\s*#|GROSS WEIGHT|NET WEIGHT|G\.W|N\.W|S\.MARKS|SHIPPING MARK|CARTON|LAGERADRESSE|FRAGT|"
    r"PO#|PO NO|PACKING LIST|INVOICE|\d+\s*(?:OF|DE|/)\s*\d+\s*(?:CAJAS|BOXES|PKGS|CTNS))\b"
)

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


def _spans(line: str) -> list[tuple[int, str]]:
    """(offset in the normalized line, normalized text) of each printed code and of runs of up to 4 codes separated only by
    spaces ("SE 0407"): a value matches whole codes, never the inside of a longer code."""
    tokens = [(m.start(), m.end(), _norm(m.group(0))) for m in re.finditer(r"[0-9A-Za-z][0-9A-Za-z./-]*", line or "")]
    tokens = [t for t in tokens if t[2]]
    out = []
    for a, (start, _, text) in enumerate(tokens):
        offset = len(_norm(line[:start]))
        out.append((offset, text))
        for b in range(a + 1, min(a + 4, len(tokens))):
            if line[tokens[b - 1][1]:tokens[b][0]].strip():
                break
            text += tokens[b][2]
            out.append((offset, text))
    return out


def _span_hits(target: str, line: str, fold: bool = False) -> list[int]:
    """Normalized offsets of target as whole code(s) of line, also glued to a marker word in front ("SN-SE0407")."""
    if not target:
        return []
    key = (lambda s: s.translate(LOOKALIKE)) if fold else (lambda s: s)
    out = []
    for offset, text in _spans(line):
        head = text[:len(text) - len(target)]
        if key(text) == key(target):
            out.append(offset)
        elif head and key(text[len(head):]) == key(target) and (_marker_verdict(head) is not None or BARE_NO.match(head)):
            out.append(offset + len(head))
    return sorted(set(out))


def _span_hit(target: str, line: str, fold: bool = False) -> Optional[int]:
    hits = _span_hits(target, line, fold)
    return hits[0] if hits else None


def _find(value: str, lines: list[str]) -> Optional[tuple[int, int]]:
    """(line index, char offset in the normalized line) where value is printed as whole code(s), allowing one OCR slip for
    long values, then once more with look-alike characters (O/0, I/1, S/5…) folded."""
    target = _norm(value)
    hit = _find_norm(target, lines)
    if hit is None and len(target) >= 4:
        hit = _find_norm(target, lines, fold=True)
    return hit


def _find_norm(target: str, lines: list[str], fold: bool = False) -> Optional[tuple[int, int]]:
    if not target:
        return None
    for i, line in enumerate(lines):
        pos = _span_hit(target, line, fold)
        if pos is not None:
            return i, pos
    if len(target) < 6:
        return None
    key = target.translate(LOOKALIKE) if fold else target
    for i, line in enumerate(lines):
        for offset, text in _spans(line):
            if _lev_at_most(key, text.translate(LOOKALIKE) if fold else text, 1):
                return i, offset
    return None


def _find_inside(value: str, lines: list[str]) -> Optional[tuple[int, int]]:
    """Where value is printed only as part of a longer code (one slip allowed for long values, look-alikes folded):
    evidence that it was read, never that it is marked."""
    target = _norm(value).translate(LOOKALIKE)
    if len(target) < 4:
        return None
    for i, line in enumerate(lines):
        norm = _norm(line).translate(LOOKALIKE)
        pos = norm.find(target)
        if pos >= 0:
            return i, pos
        if len(target) >= 6:
            for k in range(0, max(1, len(norm) - len(target) + 2)):
                for size in (len(target) - 1, len(target), len(target) + 1):
                    if 0 < size and k + size <= len(norm) and _lev_at_most(target, norm[k:k + size], 1):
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


def _marker_letters(text: str) -> str:
    """OCR digits inside a marker word are letters ("Seria1 No." -> "Serial No.", "5N" -> "SN")."""
    return re.sub(r"(?<=[A-Za-z])[015]|[015](?=[A-Za-z])", lambda m: {"0": "O", "1": "l", "5": "S"}[m.group(0)], text or "")


def _marker_verdict(text: str) -> Optional[bool]:
    """True if the nearest marker in text (reading right to left) is a serial marker, False if it is another code's marker."""
    text = _marker_letters(text)
    good = [m.end() for m in SN_MARKER.finditer(text)]
    bad = [m.end() for m in NOT_SN_MARKER.finditer(text)]
    if not good and not bad:
        return None
    return max(good, default=-1) > max(bad, default=-1)


def _box_left(boxes: list, i: int) -> Optional[int]:
    """The OCR box printed just left of box i on the same row ("SN:" read apart from its value)."""
    if i >= len(boxes):
        return None
    xs, ys = [p[0] for p in boxes[i]], [p[1] for p in boxes[i]]
    x0, top, bottom = min(xs), min(ys), max(ys)
    h = max(8.0, bottom - top)
    best, best_gap = None, None
    for j, box in enumerate(boxes):
        if j == i:
            continue
        bx, by = [p[0] for p in box], [p[1] for p in box]
        gap = x0 - max(bx)
        shared = min(bottom, max(by)) - max(top, min(by))
        if min(bx) < x0 and -0.6 * h <= gap <= 4 * h and shared > 0.5 * min(h, max(by) - min(by)):
            if best_gap is None or gap < best_gap:
                best, best_gap = j, gap
    return best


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
        left = _box_left(boxes, i)
        if left is not None:
            verdict = True if BARE_NO.match(lines[left]) else _marker_verdict(lines[left][-40:])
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


def _marked_anywhere(sn: str, text: str) -> bool:
    """The value is printed after a serial marker somewhere ("SN SE0407", "SN SE 0407", or with a look-alike slip "SN SE04O7"),
    even if a GS1 line repeats it as (10) LOT. Only whole codes count, never a code inside a longer one."""
    lines = [line for line in re.split(r"[\n|]", text or "") if line.strip()]
    target = _norm(sn)
    for i, line in enumerate(lines):
        for fold in (False, True) if len(target) >= 4 else (False,):
            if any(_transcript_marker(lines, (i, pos)) for pos in _span_hits(target, line, fold)):
                return True
    return False


def gs1_fix(result: dict, text: str) -> dict:
    """In GS1 the serial is (21), never (01) GTIN, (10) LOT, (11)/(17) dates or any other AI value, unless the label
    also prints that value after its own serial marker (makers that use one code for SN and LOT)."""
    fields = gs1(text)
    if not fields:
        return result
    out = dict(result)
    marker = re.match(r"\s*\((\d{2,4})\)", out.get("sn_marker") or "")
    other = {_norm(v) for k, v in fields.items() if k != "21"}
    glued = {_norm(k + v) for k, v in fields.items() if k != "21"}
    sn = _norm(out.get("sn"))
    is_other = sn in other or any(sn == g or (len(sn) >= 12 and _lev_at_most(sn, g, 1)) for g in glued)
    if out.get("sn") and not _marked_anywhere(out["sn"], text) and (is_other or (marker and marker.group(1) != "21")):
        out["sn"] = fields.get("21", "")
        out["sn_marker"] = "(21)" if out["sn"] else ""
        out["sn_list"] = []
    if fields.get("21") and _norm(out.get("ref")) == _norm(fields["21"]):
        out["ref"] = ""
    date = re.fullmatch(r"(\d{2})(\d{2})\d{2}", fields.get("11", ""))
    if date and 1 <= int(date.group(2)) <= 12 and 2000 + int(date.group(1)) <= time.localtime().tm_year:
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


def placeholder(sn: str) -> bool:
    """Filler the model writes when it cannot read a serial: 1234567890, 987654, 000000, XXXXXX."""
    s = _norm(sn)
    if len(s) >= 5 and len(set(s)) == 1:
        return True
    steps = {(ord(b) - ord(a)) % 10 for a, b in zip(s, s[1:])} if s.isdigit() else set()
    return len(s) >= 6 and steps in ({1}, {9})


def _transcript_marker(lines: list[str], hit: tuple[int, int]) -> Optional[bool]:
    """Marker the model wrote before the serial in its own transcript: same line, else a marker-only line above."""
    i, pos = hit
    before = _prefix_before(lines[i], pos)
    verdict = True if BARE_NO.match(before) else _marker_verdict(before[-30:])
    if verdict is not None or i == 0:
        return verdict
    values = re.findall(r"\S+", lines[i])
    column = len(re.findall(r"\S+", before))
    for j in range(i - 1, max(-1, i - 6), -1):
        header = _header_columns(lines[j])
        if any(h is not None for h in header):
            if len(header) == len(values) and len(values) > 1 and column < len(values):
                return header[column]
            break
        if len(re.findall(r"\S+", lines[j])) != len(values):
            break
    if not before.strip():
        prev = lines[i - 1]
        return True if BARE_NO.match(prev) else _marker_verdict(prev[-40:])
    return None


def _header_columns(line: str) -> list[Optional[bool]]:
    """A table header split into columns: True serial marker, False other code's marker, None plain heading ("Unit")."""
    text = _marker_letters(line)
    spans = sorted([(m.start(), m.end(), True) for m in SN_MARKER.finditer(text)] +
                   [(m.start(), m.end(), False) for m in NOT_SN_MARKER.finditer(text)])
    out, last = [], 0
    for start, end, good in spans:
        if start < last:
            continue
        out += [None] * len(re.findall(r"\S+", text[last:start]))
        out.append(good)
        tail = re.match(r"\s*(?:No\.?|N°|Number|#|[:：])", text[end:])
        last = end + (tail.end() if tail else 0)
    return out + [None] * len(re.findall(r"\S+", text[last:]))


def _check_sn(sn: str, lines: list[str], marker: Optional[bool]) -> tuple[str, str, str, Optional[float], Optional[bool]]:
    """(value, note, dropped value, confidence cap, verdict): verdict True kept, False rejected, None no serial marker
    (rejected alone, kept as a sibling of a marked serial). Evidence is the model's own transcript and sn_marker."""
    no_marker = f"Bỏ SN {sn}: không có ký hiệu số series (SN, S/N, Serial, (21)…) đứng trước"
    if placeholder(sn):
        return "", f"Bỏ SN {sn}: dãy số mẫu, không phải số series thật", "", None, False
    if _marked_anywhere(sn, "\n".join(lines)):
        return sn, "", "", None, True
    hit = _find(sn, lines)
    if hit:
        verdict = _transcript_marker(lines, hit)
        if verdict:
            return sn, "", "", None, True
        if verdict is False:
            return "", no_marker, sn, None, False
        return sn, no_marker, sn, None, None
    inside = _find_inside(sn, lines)
    if inside:
        return sn, no_marker, sn, None, False if _transcript_marker(lines, inside) is False else None
    part = _printed_prefix(sn, lines)
    if part and _transcript_marker(lines, part[:2]):
        return part[2], f"SN AI đọc thừa “{_norm(sn)[len(_norm(part[2])):]}” (mã in gần đó) – đã lấy đúng theo tem: {part[2]}", "", 0.7, True
    if marker:
        return sn, "AI đọc SN nhưng không chép dòng SN trong chữ trên tem – kiểm tra ảnh", "", 0.55, True
    return "", no_marker, sn, None, False


def _drop(result: dict, photo: str, note: str) -> dict:
    return {**result, "kind": "none", "photo": photo, "sn": "", "sn_list": [], "model": "", "ref": "", "product": "", "year": "",
            "mfg_date": "", "maker": "", "country": "", "confidence": 0.0, "check": note}


def known_codes(item: Optional[dict]) -> set:
    """Models, references and product codes the request lists for this item (main and accessories), look-alike folded."""
    codes = set()
    for part in [item or {}] + list((item or {}).get("phu_kien") or []):
        for field in ("model", "ref", "ky_ma_hieu"):
            for code in re.split(r"[;,/\n]+", str(part.get(field) or "")):
                if len(_norm(code)) >= 4:
                    codes.add(_norm(code).translate(LOOKALIKE))
    return codes


async def ground(result: dict, jpeg: bytes = b"", known: Iterable[str] = ()) -> dict:
    """Check the vision answer against itself and the request; the model is the only reader (a second OCR reader
    reads small, boxed or curved print far worse than the model, so it can only veto correct values).
    known: request codes – a model/REF the request lists is kept even when the transcript does not show it."""
    sn = result.get("sn") or ""
    if result.get("photo", "tem") != "tem" or (result.get("kind") == "none" and not sn):
        return result
    if result.get("kind") == "none":
        result = {**result, "kind": "other"}
    text = result.get("text") or ""
    if _is_shipping(text):
        return _drop(result, "van_chuyen", "Tem vận chuyển / kiện hàng – không phải tem thiết bị")
    known = set(known)
    lines = [line for line in re.split(r"[\n|]", text) if line.strip()]
    result = gs1_fix(result, text)
    sn = result.get("sn") or ""
    sns = [s for s in result.get("sn_list") or [] if s] or _split_by_ocr(sn, lines) or ([sn] if sn else [])
    marker = _marker_verdict(result.get("sn_marker") or "")
    checks = [_check_sn(s, lines, marker) for s in sns]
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
    inferred = False
    for field in ("model", "ref"):
        value = result.get(field) or ""
        if not _norm(value) or not lines or _norm(value).translate(LOOKALIKE) in known:
            continue
        if not _find(value, lines) and _text_support(value, text) < 0.5:
            notes.append(f"Bỏ {field} {value}: AI không chép mã này trong chữ đọc được trên tem (tự suy ra)")
            result = {**result, field: ""}
            inferred = True
    # kind_ai: the AI's row pick, kept for the shooting-order pass (app.sequence) on labels that do not count as a tem
    if not kept:
        notes.append("Tem không có ký hiệu số series – không tính là tem")
        return {**result, "kind": "none", "kind_ai": result.get("kind"), "photo": "khong_sn", "sn": "", "sn_list": [], "dropped_sn": dropped,
                "check": "; ".join(notes)}
    if not (result.get("model") or "").strip() and not (result.get("ref") or "").strip() and not inferred:
        notes.append("Tem không có model hay ký mã hiệu – không tính là tem")
        return {**result, "kind": "none", "kind_ai": result.get("kind"), "photo": "khong_model", "sn": "", "sn_list": [], "check": "; ".join(notes)}
    out = {**result, "sn": kept[0], "sn_list": kept if len(kept) > 1 else []}
    if notes:
        out["check"] = "; ".join(notes)
    return out
