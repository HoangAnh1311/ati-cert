"""Check the vision model's answer against the printed label before using it.

The first pass uses the model's transcript ("text") and fields:
  * REF, LOT and SN need independent evidence: a marked value, a table column or the corresponding GS1 field;
  * a single missing serial line on a model-only label can be kept for review at low confidence;
  * filler serials (1234567890, 000000) and shipping / logistics labels are rejected;
  * the request can corroborate a model or REF, never a lot or serial;
  * a serial-free label still carries product, batch and manufacturing evidence.
Live captures also need independent pixel or typed barcode evidence.
"""
import asyncio
import io
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Iterable, Optional

from PIL import Image

log = logging.getLogger("gskt")

_engine = None
# Serialize this reader without occupying the shared upload and storage threads.
_pixel_reader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="label-ocr")
_gate = asyncio.Semaphore(4)

SN_MARKER = re.compile(
    r"(?:\bS\s*/\s*N[O0]?\b|\bSN\b|\bS\.N\b\.?|\bSERIAL(?:NUMBER|NO)?\b|\bSER\b|\bS[EÉ]RIE\b|\bSERIEN(?:NUMMER)?\b|"
    r"\bSERVICE\s*TAG\b|\bST\s*[:：#]|\(21\)|N[°º](?:\s+DE\s+S[EÉ]RIE)?|№|\bN[UÚ]MERO DE S[EÉ]RIE\b|\bSNO\b|\bS\.\s*NO\b|"
    r"製造番号|製造號碼|製造NO|序列号|序列號|出厂编号|出廠編號|机号|機番|シリアル|제조번호|일련번호|시리얼)", re.I
)
BARE_NO = re.compile(r"(?i)^\s*(?:NO|N0)\s*[.:#]?\s*$")
NOT_SN_MARKER = re.compile(
    r"(?:\bLOT\b|\bBATCH\b|\bREF\b|\bCAT\b|\bP\s*/\s*N\b|\bP\s*/\s*T\b|\bPART\b|\bPO\b|\bP\.O\.|\bORDER\b|\bMODEL\b|\bTYPE\b|\bBOARD\b|"
    r"\bPKG\b|\bCONT\b|\bPRO\b|\bAWB\b|\bHAWB\b|\bMAWB\b|\bINVOICE\b|\bTRACKING\b|\bUDI\b|\(01\)|\(10\)|\(11\)|\(17\)|\bQTY\b|\bGTIN\b|\bCASE\b|\bEX\s*[:：]|\bEXPRESS\b)", re.I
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


GS1_CODES = {"21": "sn", "10": "lot", "240": "ref", "241": "ref"}
# Match the heading itself, not an arbitrary 30-character window before a candidate.
# Keep other headings as boundaries so "LOT No.", "Model N°" etc. never lend their number to SN.
CODE_MARKER = re.compile(
    r"\((?P<ai>\d{2,4})\)\s*(?P<element>[0-9A-Za-z][^()\s|]*)?|(?<![\w./-])(?:"
    r"(?P<ref>R[EÉ]F(?:[EÉ]RENCE)?\b|CAT(?:ALOG(?:UE)?)?\b|(?:ART(?:ICLE)?|PRODUCT)\.?\s*NO\b|D?P\s*/\s*N\b|PART\b)|"
    r"(?P<lot>LOT\b|BATCH\b|SỐ\s+LÔ\b)|"
    rf"(?P<sn>{SN_MARKER.pattern}|^\s*N[O0]\b)|"
    rf"(?P<other>{NOT_SN_MARKER.pattern}|\b(?:MFG|MFD|DATE|EXP|REV|UNIT)\b))"
    r"(?:[\s.-]*(?:N[O0]\b|NR\b|NUMBER\b|N[°º]|番号|번호))?[\s.:：#\])=-]*",
    re.I,
)
CODE_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9./_-]*")


def _evidence(lines: list[str], siblings: Iterable[str] = ()) -> dict[str, set[str]]:
    """Whole codes directly under their own headings. Never infer a column from a row already containing data."""
    found = {"sn": set(), "ref": set(), "lot": set()}
    listed = {_norm(s) for s in siblings}
    header = []
    continuation = 0
    for line in lines:
        line = line.strip()
        markers = list(CODE_MARKER.finditer(_marker_letters(line)))
        if markers:
            header, continuation = [], 0
            # Consume each GS1 value with its AI: "(10)SN-ABC" is a lot, not an SN marker.
            fields = [GS1_CODES.get(m["ai"]) if m["ai"] else m.lastgroup for m in markers]
            ends = [m.start() for m in markers[1:]] + [len(line)]
            values = [line[m.start("element"):m.end()] if m["element"] else line[m.end():end].strip()
                      for m, end in zip(markers, ends)]
            if not any(values) and not line[:markers[0].start()].strip(" [("):
                header = fields
                continue
        elif header:
            fields = header
            values = line.split() if len(header) > 1 else [line]
            if len(header) == 1 or len(header) != len(values):
                header = []
            if len(fields) != len(values):
                continue
        elif continuation and CODE_TOKEN.fullmatch(line) and len(_norm(line)) == continuation and _norm(line) in listed:
            found["sn"].add(_norm(line))
            continue
        else:
            continuation = 0
            continue

        for field, value in zip(fields, values):
            continuation = 0
            first = CODE_TOKEN.match(value)
            if field not in found or not first:
                continue
            code = _norm(first.group())
            found[field].add(code)
            if field != "sn":
                continue
            # Short groups of a spaced serial ("SE 0407", "3601 2400 8755") are one code.
            joined = ""
            for part in value.split()[:4]:
                if len(_norm(part)) > 4 or not CODE_TOKEN.fullmatch(part):
                    break
                joined += _norm(part)
                found[field].add(joined)
            # Only a contiguous printed run can extend a serial heading to list siblings.
            if len(listed) > 1 and code in listed and len(code) >= 6:
                for part in re.split(r"[\s,;]+", value):
                    if len(_norm(part)) != len(code) or _norm(part) not in listed:
                        break
                    found["sn"].add(_norm(part))
                else:
                    if not header:
                        continuation = len(code)
    return found


def _supported(value: str, printed: set[str]) -> bool:
    code = _norm(value)
    return bool(code) and (code in printed or (len(code) >= 4 and any(
        code.translate(LOOKALIKE) == v.translate(LOOKALIKE) for v in printed)))


def _marked_anywhere(sn: str, text: str) -> bool:
    """A separate SN marking counts even when GS1 repeats this code as (10)."""
    return not (placeholder(sn) or _date_like(sn)) and _supported(sn, _evidence(re.split(r"[\n|]", text or ""))["sn"])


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
    if out.get("sn") and not out.get("sn_list") and (is_other or (marker and marker.group(1) != "21")) and not _marked_anywhere(out["sn"], text):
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
    if len(target) < 12:  # split_sns needs at least two six-character codes
        return []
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


def _date_like(value: str) -> bool:
    """Years and calendar dates, not a blanket ban on six-digit serials."""
    return bool(re.fullmatch(
        r"(?:19|20)\d{2}(?:[-./ ]?(?:0[1-9]|1[0-2])(?:[-./ ]?(?:0[1-9]|[12]\d|3[01]))?)?"
        r"|(?:(?:0[1-9]|[12]\d|3[01])[-./ ]?)?(?:0[1-9]|1[0-2])[-./ ]?(?:19|20)\d{2}"
        r"|\d{1,4}[-./]\d{1,2}[-./]\d{1,4}", value.strip()))


def _check_sn(sn: str, lines: list[str], marker: Optional[bool], printed: Optional[set[str]] = None
              ) -> tuple[str, str, str, Optional[float], Optional[bool]]:
    """(value, note, dropped value, confidence cap, verdict). A reported marker cannot override contrary text."""
    if printed is None:
        printed = _evidence(lines)["sn"]
    no_marker = f"Bỏ SN {sn}: thiếu ký hiệu số series ngay trước mã này trên tem"
    if placeholder(sn):
        return "", f"Bỏ SN {sn}: dãy số mẫu, không phải số series thật", "", None, False
    if _date_like(sn):
        return "", f"Bỏ SN {sn}: giống ngày tháng", "", None, False
    if _supported(sn, printed):
        return sn, "", "", None, True
    part = _printed_prefix(sn, lines)
    if part and _norm(part[2]) in printed and not placeholder(part[2]) and not _date_like(part[2]):
        return part[2], f"SN AI đọc thừa “{_norm(sn)[len(_norm(part[2])):]}” (mã in gần đó) – đã lấy đúng theo tem: {part[2]}", "", 0.7, True
    if (marker and not printed and re.fullmatch(r"(?=.*\d)(?=.*[A-Za-z])[A-Za-z0-9]{10,}", sn)
            and not _find(sn, lines) and not _find_inside(sn, lines)):
        return sn, "AI đọc SN nhưng không chép dòng SN trong chữ trên tem – kiểm tra ảnh", "", 0.55, True
    return "", no_marker, "", None, None


def _drop(result: dict, photo: str, note: str) -> dict:
    return {**result, "kind": "none", "photo": photo, "sn": "", "sn_marker": "", "sn_list": [], "model": "", "ref": "", "lot": "", "product": "", "year": "",
            "mfg_date": "", "maker": "", "country": "", "confidence": 0.0, "check": note}


def overview(result):
    out = _drop(result, "thiet_bi", "Ảnh toàn cảnh hoặc không đọc rõ tem")
    for key in ("barcode", "boxes", "reread", "dropped_sn", "kind_ai"):
        out.pop(key, None)
    out["text"] = ""
    return out


def stored_photo(ai):
    """Quarantine old, internally inconsistent reads without changing the saved source."""
    if not ai or ai.get("photo") not in ("tem", "khong_sn", "khong_model"):
        return ai
    label = (ai.get("boxes") or {}).get("label")
    if label and len(label) == 4 and (label[2] - label[0]) * (label[3] - label[1]) < 0.04:
        return overview(ai)
    if ai.get("pixel_checked") or any((ai.get("barcode") or {}).get(k) for k in ("sn", "lot", "ref")):
        return ai
    sn, ref, lot = (_norm(ai.get(k)) for k in ("sn", "ref", "lot"))
    if not (sn or ref or lot):
        return ai
    text = ai.get("text") or ""
    # Fictitious template reads often contain a counting sequence, the same number
    # under two incompatible headings, or a serial made almost entirely of zeros.
    example_ref = ref.isdigit() and len(ref) >= 5 and (placeholder(ref) or
        all(ord(b) - ord(a) == 1 for a, b in zip(ref, ref[1:])))
    example_sn = re.fullmatch(r"[1-9]0{5,}[0-9]", sn) and not ai.get("sn_list")
    serials = re.findall(r"(?i)\bS\s*/?\s*N\b\s*[:：#]?\s*(\d{6,})\b", text)
    if (example_ref or example_sn or any(placeholder(value) for value in serials)
            or (ref.isdigit() and _marked_anywhere(ref, text))):
        return overview(ai)
    return ai


def _serial_heading(text):
    """A printed serial field, not a generic number sign or an instruction about SN."""
    text = text.strip(" []:：#.-")
    if text == "(21)":
        return True
    match = CODE_MARKER.fullmatch(text)
    return bool(match and match["sn"] and SN_MARKER.fullmatch(match["sn"])
                and match["sn"].upper() not in ("N°", "Nº", "№"))


def _pixel_check(ai, jpeg):
    """No request text or candidate codes are supplied to the second reader."""
    lines, boxes, _, scores = _ocr(jpeg)
    lines = [line if score >= 0.55 else "" for line, score in zip(lines, scores)]
    barcode = ai.get("barcode") or {}
    listed = ai.get("sn_list") or ([ai["sn"]] if ai.get("sn") else [])
    # Never let an instruction such as "see SN on label" qualify a number elsewhere.
    printed = _evidence(lines, listed)
    marked = {_norm(v) for line in lines if (v := gs1(line).get("21"))}
    if len(listed) > 1:
        for i, line in enumerate(lines):
            heading = CODE_MARKER.match(line.strip())
            if heading and _serial_heading(heading.group()):
                block = [line]
                for following in lines[i + 1:]:
                    if not CODE_TOKEN.fullmatch(following) or CODE_MARKER.match(following):
                        break
                    block.append(following)
                marked.update(_evidence(block, listed)["sn"])

    def decoded(key, value):
        return _norm(value) in {_norm(v) for v in barcode.get(key) or []}

    def serial(value):
        if decoded("sn", value):
            return True
        if _supported(value, marked):
            return True
        for i, line in enumerate(lines):
            for offset in _span_hits(_norm(value), line, fold=True):
                before = _prefix_before(line, offset).strip()
                if before:
                    markers = list(CODE_MARKER.finditer(before))
                    if (markers and (len(markers) > 1 or not before[:markers[-1].start()].strip(" [("))
                            and _serial_heading(before[markers[-1].start():])
                            and _supported(value, _evidence([line])["sn"])):
                        return True
                    continue
                for neighbor in (_box_left(boxes, i), _line_above(boxes, i)):
                    if neighbor is not None and _serial_heading(lines[neighbor]):
                        return True
        return False

    out = dict(ai, pixel_checked=True)
    kept = [v for v in listed if serial(v)]
    if not kept:
        out.update(sn="", sn_list=[], sn_marker="", dropped_sn="", photo="khong_sn")
        out.pop("reread", None)
    else:
        out.update(sn=kept[0], sn_list=kept if len(kept) > 1 else [])
    for key in ("ref", "lot"):
        value = ai.get(key)
        if not value or decoded(key, value) or _supported(value, printed[key]):
            continue
        if any(_supported(value, values) for values in printed.values()) or not _find(value, lines):
            out[key] = ""
    if not kept and not (out.get("ref") or out.get("lot")):
        visible = any(_find(ai[k], lines) for k in ("model", "year", "maker") if ai.get(k))
        if not visible:
            return overview(ai)
    if listed and not kept:
        out["check"] = "Không xác nhận được ký hiệu và số sê-ri trên ảnh"
    return out


async def confirm_photo(ai, jpeg):
    if ai.get("photo") not in ("tem", "khong_sn", "khong_model"):
        return ai
    try:
        return await asyncio.get_running_loop().run_in_executor(_pixel_reader, _pixel_check, ai, jpeg)
    except Exception:
        log.warning("Independent label verification unavailable; skipping auto-fill", exc_info=True)
        return overview(ai)


def known_codes(item: Optional[dict]) -> set:
    """Models, references and product codes the request lists for this item (main and accessories), look-alike folded."""
    codes = set()
    for part in [item or {}] + list((item or {}).get("phu_kien") or []):
        for field in ("model", "ref", "ky_ma_hieu"):
            for code in re.split(r"[;,/\n]+", str(part.get(field) or "")):
                if len(_norm(code)) >= 4:
                    codes.add(_norm(code).translate(LOOKALIKE))
    return codes


def validate_codes(result: dict, known: Iterable[str] = (), *, allow_missing_line: bool = False) -> dict:
    """Return a checked copy of a stored OCR dict, without reclassifying the photo or reading an image.

    Only typed decoded barcode fields count, never raw/plain symbols or a reported sn_marker alone.
    Pass known_codes(item) to allow a request-backed REF. The missing-line exception is for live review only.
    """
    out = dict(result)
    lines = [line for line in re.split(r"[\n|]", result.get("text") or "") if line.strip()]
    sn = result.get("sn") or ""
    sns = [s for s in result.get("sn_list") or [] if s] or split_sns(sn) or _split_by_ocr(sn, lines) or ([sn] if sn else [])
    evidence = _evidence(lines, sns)
    barcode = result.get("barcode") or {}
    for field, printed in evidence.items():
        decoded = barcode.get(field) or []
        printed.update(_norm(v) for v in ([decoded] if isinstance(decoded, str) else decoded) if v)
    known = set(known)
    notes, kept = [], []
    for field in ("ref", "lot"):
        value = result.get(field) or ""
        if value and not _supported(value, evidence[field]) and not (field == "ref" and _norm(value).translate(LOOKALIKE) in known):
            out[field] = ""
            notes.append(f"Bỏ {field.upper()} {value}: thiếu ký hiệu tương ứng trên tem")

    # Legacy review path: one omitted S/N line, no competing label codes or serial candidates.
    missing = (allow_missing_line and sn and len(sns) == 1 and not any(evidence.values())
               and not result.get("ref") and not result.get("lot") and not barcode
               and _norm(sn).translate(LOOKALIKE) not in known
               and re.fullmatch(r"(?i)S\s*/\s*N[.:]?", (result.get("sn_marker") or "").strip())
               and re.search(r"(?im)^\s*model\b\s*[:：]\s*\w", result.get("text") or "")
               and all(not re.search(r"\d", line) or re.match(r"(?i)^\s*model\b", line) for line in lines))
    for candidate in sns:
        value, note, _, cap, verdict = _check_sn(candidate, lines, bool(missing), evidence["sn"])
        if verdict and value not in kept:
            kept.append(value)
        if cap is not None:
            out["confidence"] = min(float(result.get("confidence") or 0), cap)
        if note:
            notes.append(note)
    out.update(sn=kept[0] if kept else "", sn_list=kept if len(kept) > 1 else [])
    if not kept:
        out["sn_marker"] = ""
    if out.get("dropped_sn") and not _supported(out["dropped_sn"], evidence["sn"]):
        out["dropped_sn"] = ""
    if notes:
        out["check"] = "; ".join(filter(None, [result.get("check"), *notes]))
    return out


async def ground(result: dict, jpeg: bytes = b"", known: Iterable[str] = ()) -> dict:
    """Check a live vision answer against its transcript and request, then classify the label."""
    if result.get("photo", "tem") != "tem":
        return result
    if result.get("kind") == "none" and not (result.get("sn") or result.get("sn_list")):
        return validate_codes(result, known)
    if result.get("kind") == "none":
        result = {**result, "kind": "other"}
    text = result.get("text") or ""
    if _is_shipping(text):
        return _drop(result, "van_chuyen", "Tem vận chuyển / kiện hàng – không phải tem thiết bị")
    known = set(known)
    lines = [line for line in re.split(r"[\n|]", text) if line.strip()]
    result = gs1_fix(result, text)
    # normalize_result suppresses SN when its automatic (10) LOT duplicates it. Restore
    # that candidate only if the label independently marks the same whole code as SN.
    lot = result.get("lot")
    if lot and not (result.get("sn") or result.get("sn_list")) and _norm(lot) == _norm(gs1(text).get("10")) and _marked_anywhere(lot, text):
        result = {**result, "sn": lot, "lot": ""}
    had_ref = bool(result.get("ref"))
    result = validate_codes(result, known, allow_missing_line=True)
    notes = [result["check"]] if result.get("check") else []
    inferred = had_ref and not result.get("ref")
    model = result.get("model") or ""
    if _norm(model) and lines and _norm(model).translate(LOOKALIKE) not in known:
        if not _find(model, lines) and _text_support(model, text) < 0.5:
            notes.append(f"Bỏ model {model}: AI không chép mã này trong chữ đọc được trên tem (tự suy ra)")
            result["model"] = ""
            inferred = True
    # Keep the row hint for sequence placement. A serial-free label still contributes its own facts.
    if not result["sn"]:
        return {**result, "kind_ai": result.get("kind"), "photo": "khong_sn",
                "check": "; ".join(notes)}
    if not any((result.get(k) or "").strip() for k in ("model", "ref", "lot")) and not inferred:
        notes.append("Tem chỉ có SN – kiểm tra thiết bị tương ứng")
        return {**result, "kind": "other", "kind_ai": result.get("kind"), "photo": "khong_model", "check": "; ".join(notes)}
    if notes:
        result["check"] = "; ".join(notes)
    return result
