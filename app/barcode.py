"""Barcodes printed on device labels (GS1 DataMatrix / GS1-128 / QR, HIBC, plain Code 128): exact SN / LOT / REF / dates.

  decode(jpeg)                       -> symbols   server-side read of the stored (compressed) photo
  fields(symbols, client_symbols)    -> dict      label fields of one photo (client symbols: read by the browser on the original file)
  reconcile(ai_result, fields)       -> dict      the vision answer with the barcode's SN / LOT / REF / year; never invents

A decoded symbol is right character for character (Reed-Solomon / check characters), so on a look-alike difference
(O/0, S/5, I/1…) or a contradiction the barcode wins; what no symbol encodes stays as the model read it.
"""
import calendar
import datetime
import io
import re
import sys
from pathlib import Path
from typing import Iterable, Optional

from . import verify

_DEPS = Path(__file__).resolve().parent.parent / ".pydeps"
if _DEPS.is_dir() and str(_DEPS) not in sys.path:
    sys.path.append(str(_DEPS))

GS = "\x1d"
GS1_IDS = ("]C1", "]d2", "]Q3", "]e0", "]J1")
FIXED = {"00": 18, "01": 14, "02": 14, "03": 14, "04": 16, "11": 6, "12": 6, "13": 6, "15": 6, "16": 6, "17": 6, "20": 2,
         "402": 17, "422": 3, "424": 3, "426": 3, "7003": 10, "7006": 6, "8005": 6}
VARIABLE = {"10": 20, "21": 20, "22": 20, "30": 8, "37": 8, "235": 28, "240": 30, "241": 30, "242": 6, "243": 20, "250": 30,
            "251": 30, "253": 30, "254": 20, "255": 25, "400": 30, "401": 30, "403": 30, "420": 20, "421": 12, "423": 15,
            "425": 15, "427": 3, "7004": 4, "7007": 12, "8008": 12, "8020": 25}
NUMERIC = re.compile(r"0[0-4]|1[1-7]|20|30|37|41\d|402|42[2-7]|3\d{3}|7003|7006|8005")
DATES = {"11": "prod_date", "17": "exp_date"}
HIBC_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ-. $/+%"
HIBC_DATE = {"2": (6, "%m%d%y"), "3": (6, "%y%m%d"), "4": (8, "%y%m%d%H"), "5": (5, "%y%j"), "6": (7, "%y%j%H"), "7": (0, "")}
URL_SN = re.compile(r"(?i)[?&#/](?:serial(?:_?no|number)?|s/?n)=([0-9A-Za-z][0-9A-Za-z./-]{2,39})")
PLAIN = re.compile(r"[0-9A-Za-z][0-9A-Za-z./-]{2,39}")
FIELDS = ("gtin", "sn", "lot", "ref", "prod_date", "exp_date")
# GS1 DataBar omni / limited and ITF are left out: they find "symbols" in label texture and only ever carry a GTIN
FORMATS = ("DataMatrix", "QRCode", "MicroQRCode", "Code128", "Code39", "Code93", "EAN13", "EAN8", "UPCA", "UPCE", "PDF417",
           "Aztec", "DataBarExpanded")
UPSCALE_BELOW = 2400
LABEL_PHOTOS = ("tem", "khong_sn", "khong_model")  # app.verify.ground keeps SN-less / model-less labels as such


# ---- GS1 element strings -------------------------------------------------------------------------------------------

def _spec(ai: str) -> Optional[tuple]:
    """(fixed length or 0, max length) of a GS1 Application Identifier, None when unknown."""
    if ai in FIXED:
        return FIXED[ai], FIXED[ai]
    if ai in VARIABLE:
        return 0, VARIABLE[ai]
    if re.fullmatch(r"41[0-7]", ai) or re.fullmatch(r"3[1-6]\d\d", ai):
        return (13, 13) if ai.startswith("41") else (6, 6)
    if re.fullmatch(r"39[0-4]\d", ai):
        return 0, 18
    if re.fullmatch(r"9\d", ai):
        return 0, 90
    return None


def _ai_at(s: str, i: int) -> str:
    """GS1 AIs are prefix-free, so the first known 2/3/4-digit prefix is the AI."""
    for n in (2, 3, 4):
        ai = s[i:i + n]
        if len(ai) == n and ai.isdigit() and _spec(ai):
            return ai
    return ""


def _elements(s: str) -> Optional[list]:
    """[(AI, value)] of an element string (FNC1 as GS); without separators a variable field runs to the end."""
    out, i = [], 0
    while i < len(s):
        if s[i] == GS:
            i += 1
            continue
        ai = _ai_at(s, i)
        if not ai:
            return None
        i += len(ai)
        fixed, most = _spec(ai)
        if fixed:
            value = s[i:i + fixed]
            if len(value) < fixed:
                return None
            i += fixed
        else:
            end = s.find(GS, i)
            end = len(s) if end < 0 else end
            value, i = s[i:end], end
            if not value or len(value) > most:
                return None
        out.append((ai, value))
    return out or None


def _hri(s: str) -> Optional[list]:
    """"(01)0888…(21)4712" printed or encoded with parentheses."""
    parts = re.findall(r"\((\d{2,4})\)([^()]*)", s)
    if not parts or "".join(f"({a}){v}" for a, v in parts) != s.strip() or not all(_spec(a) for a, _ in parts):
        return None
    return [(a, v.strip()) for a, v in parts]


def check_digit_ok(digits: str) -> bool:
    """GS1 mod-10 check digit (GTIN-8/12/13/14, SSCC, GLN)."""
    if not digits.isdigit() or len(digits) < 2:
        return False
    total = sum(int(c) * (3 if i % 2 == 0 else 1) for i, c in enumerate(reversed(digits[:-1])))
    return (10 - total % 10) % 10 == int(digits[-1])


def gs1_date(value: str, end_of_month: bool = False) -> Optional[datetime.date]:
    """YYMMDD with the GS1 century window (-49…+50 years around today); DD 00 = the month (its last day for expiry)."""
    m = re.fullmatch(r"(\d{2})(\d{2})(\d{2})", value or "")
    if not m:
        return None
    yy, month, day = (int(g) for g in m.groups())
    this = datetime.date.today().year
    year = this - this % 100 + yy
    if year - this >= 51:
        year -= 100
    elif this - year >= 50:
        year += 100
    if not 1 <= month <= 12 or day > calendar.monthrange(year, month)[1]:
        return None
    if day == 0:
        day = calendar.monthrange(year, month)[1] if end_of_month else 1
    return datetime.date(year, month, day)


def _gs1_fields(elements: list, today: datetime.date) -> dict:
    out, rejected = {}, []
    for ai, value in elements:
        if NUMERIC.fullmatch(ai) and not value.isdigit():
            rejected.append(f"({ai}){value}: không phải số")
            continue
        if not re.fullmatch(r"[!-~]+", value):
            rejected.append(f"({ai}){value}: ký tự không hợp lệ")
            continue
        if ai in ("00", "01", "02", "03") or re.fullmatch(r"41\d", ai):
            if not check_digit_ok(value):
                rejected.append(f"({ai}){value}: sai check digit")
                continue
        if ai == "01":
            out.setdefault("gtin", value)
        elif ai == "10":
            out.setdefault("lot", value)
        elif ai == "21":
            out.setdefault("sn", value)
        elif ai in ("240", "241"):
            out.setdefault("ref", value)
        elif ai in DATES:
            date = gs1_date(value, ai == "17")
            if not date:
                rejected.append(f"({ai}){value}: ngày không hợp lệ")
            elif ai == "11" and date > today:
                rejected.append(f"(11){value}: ngày sản xuất trong tương lai")
            else:
                out[DATES[ai]] = date.isoformat()
    if out.get("exp_date") and out.get("prod_date") and out["exp_date"] < out["prod_date"]:
        rejected.append(f"(17){out.pop('exp_date')}: hạn dùng trước ngày sản xuất")
    if rejected:
        out["rejected"] = rejected
    return out


# ---- HIBC (Health Industry Bar Code, "+…" with a mod-43 check character) -----------------------------------------------

def _hibc_date(rest: str) -> tuple:
    """$$ secondary: (expiry ISO date or "", what follows the date)."""
    if re.match(r"[01]\d{3}", rest):
        fmt, size = "%m%y", 4
    elif rest[:1] in HIBC_DATE:
        size, fmt = HIBC_DATE[rest[0]]
        rest = rest[1:]
    else:
        return "", rest
    if not size:
        return "", rest
    try:
        date = datetime.datetime.strptime(rest[:size], fmt).date()
    except ValueError:
        return "", rest
    if fmt == "%m%y":
        date = date.replace(day=calendar.monthrange(date.year, date.month)[1])
    return date.isoformat(), rest[size:]


def _hibc_secondary(s: str, today: datetime.date) -> dict:
    out = {}
    s, *supplement = s.split("/")
    if s.startswith("$$"):
        rest = s[2:]
        serial = rest.startswith("+")
        exp, value = _hibc_date(rest[1:] if serial else rest)
        if exp:
            out["exp_date"] = exp
        if value:
            out["sn" if serial else "lot"] = value
    elif s.startswith("$+"):
        out["sn"] = s[2:]
    elif s.startswith("$"):
        out["lot"] = s[1:]
    elif re.match(r"\d{5}.", s):
        out["lot"] = s[5:]
    for part in supplement:
        m = re.fullmatch(r"(14|16)D(\d{8})", part)
        if m:
            try:
                date = datetime.datetime.strptime(m.group(2), "%Y%m%d").date()
            except ValueError:
                continue
            if m.group(1) == "14":
                out["exp_date"] = date.isoformat()
            elif date <= today:
                out["prod_date"] = date.isoformat()
    return {k: v for k, v in out.items() if v}


def parse_hibc(text: str, today: Optional[datetime.date] = None) -> Optional[dict]:
    """{ref, lot, sn, exp_date, prod_date} of a HIBC primary / secondary / concatenated symbol, None if not HIBC."""
    s = (text or "").strip().upper()
    if len(s) < 4 or s[0] != "+" or any(c not in HIBC_CHARS for c in s):
        return None
    if HIBC_CHARS[sum(HIBC_CHARS.index(c) for c in s[:-1]) % 43] != s[-1]:
        return None
    today = today or datetime.date.today()
    body = s[1:-1]
    if body[:1].isalpha():
        primary, _, secondary = body.partition("/")
        m = re.fullmatch(r"([A-Z][0-9A-Z]{3})([0-9A-Z]{1,18})(\d)", primary)
        if not m:
            return None
        out = {"ref": m.group(2)}
        if secondary:
            out.update(_hibc_secondary(secondary, today))
        return out
    return _hibc_secondary(body[:-1], today) or None


# ---- one symbol -> fields --------------------------------------------------------------------------------------------

def parse(symbol: dict, today: Optional[datetime.date] = None) -> dict:
    """{kind: gs1|hibc|url|plain|other, gtin, lot, sn, ref, prod_date, exp_date, plain, rejected, raw} of one decoded symbol."""
    text, sid = symbol.get("text") or "", symbol.get("sid") or ""
    today = today or datetime.date.today()
    raw = text.replace(GS, "<GS>")
    elements = None
    if sid in GS1_IDS:
        gtin_only = re.fullmatch(r"DataBar(Omni|Limited|Ltd|Stk|StkOmni)?", symbol.get("format") or "")
        elements = [("01", text)] if gtin_only else _hri(text) or _elements(text)
    elif text.startswith("("):
        elements = _hri(text)
    elif re.fullmatch(r"01\d{14}\d{2}.+", text):
        # GS1 data in a symbol without the leading FNC1 (non-GS1 DataMatrix): only when it parses fully into GTIN + LOT/SN/date
        elements = _elements(text)
        if not elements or not any(ai in ("10", "21", "11", "17") for ai, _ in elements[1:]):
            elements = None
    if elements:
        return {"kind": "gs1", **_gs1_fields(elements, today), "raw": raw}
    hibc = parse_hibc(text, today)
    if hibc:
        return {"kind": "hibc", **hibc, "raw": raw}
    url = re.match(r"(?i)https?://", text)
    if url:
        found = URL_SN.search(text)
        return {"kind": "url", **({"plain": found.group(1)} if found else {}), "raw": raw}
    if PLAIN.fullmatch(text.strip()):
        return {"kind": "plain", "plain": text.strip(), "raw": raw}
    return {"kind": "other", "raw": raw}


def fields(symbols: Iterable[dict], client_symbols: Optional[Iterable[dict]] = None) -> dict:
    """Label fields of one photo from its decoded symbols (browser reads of the original first, then the server's).
    Values are lists of distinct values; `items` keeps each symbol's own fields (which LOT goes with which GTIN)."""
    today = datetime.date.today()
    seen, items = set(), []
    for symbol in list(client_symbols or []) + list(symbols or []):
        text = (symbol or {}).get("text") or ""
        if not text or text in seen:
            continue
        seen.add(text)
        items.append(parse(symbol, today))
    out = {k: [] for k in FIELDS + ("plain", "raw", "rejected")}
    for item in items:
        for key in FIELDS + ("plain",):
            if item.get(key) and item[key] not in out[key]:
                out[key].append(item[key])
        out["raw"].append(item["raw"])
        out["rejected"] += item.get("rejected", [])
    years = {d[:4] for d in out["prod_date"]}
    out["year"] = years.pop() if len(years) == 1 else ""
    out["items"] = items
    return out


# ---- the vision answer + barcode ---------------------------------------------------------------------------------------

# characters a reader mistakes for one another on label print; two different codes of the same length are
# "look-alike" only when every differing position is one of these pairs (digits never pair with digits)
CONFUSABLE = {frozenset(p) for group in ("0ODQ", "1IL", "5S", "8B", "2Z", "6G", "GQC", "UV") for p in
              ((x, y) for x in group for y in group if x != y)}


def _alike(a: str, b: str) -> bool:
    a, b = verify._norm(a), verify._norm(b)
    return len(a) == len(b) > 0 and all(x == y or frozenset((x, y)) in CONFUSABLE for x, y in zip(a, b))


def _find(value: str, decoded: list) -> Optional[str]:
    """The decoded value the model read (exactly, else up to look-alike characters), None when none."""
    norm = verify._norm(value)
    if not norm:
        return None
    return next((d for d in decoded if verify._norm(d) == norm), None) or next((d for d in decoded if _alike(d, value)), None)


def _seen(value: str, text: str) -> bool:
    """The transcript shows this value somewhere (up to look-alike characters), e.g. in the human-readable line."""
    v, t = verify._norm(value), verify._norm(text)
    return bool(v) and any(_alike(v, t[i:i + len(v)]) for i in range(len(t) - len(v) + 1))


def _one_product(f: dict, key: str, values: list) -> bool:
    """All these values come from symbols of a single product (one GTIN or none), e.g. several units of one box."""
    gtins = {i.get("gtin") for i in f.get("items", []) if i.get(key) in values}
    return len(gtins) <= 1


MARKERS = {
    "sn": r"S/?N|SER(?:IAL)?(?:\s*NO)?\.?|SERIAL\s*NUMBER",
    "lot": r"LOT(?:\s*NO)?\.?|BATCH(?:\s*NO)?\.?",
    "ref": r"REF|CAT\.?\s*NO\.?|P/N|PART\s*NO\.?",
}


def _printed(field: str, text: str) -> list:
    """Values the transcript shows right after the field's own marker ("LOT OC503739", "SN: M61747")."""
    pattern = rf"(?<![0-9A-Z])(?:{MARKERS[field]})(?![A-Z])\s*[:：#.]?\s*([0-9A-Z][0-9A-Z./-]{{2,}})"
    return [m.group(1) for m in re.finditer(pattern, (text or "").upper())]


def reconcile(ai: dict, f: Optional[dict]) -> dict:
    """SN / LOT / REF / year of a vision answer checked against the photo's symbols; every change is noted in `check`.
    - A model value equal to a decoded one up to look-alike characters (O/0, S/5, G/Q…) takes the decoded characters.
    - An empty field is filled only with a decoded value the transcript also shows (the model saw it, did not map it)
      and when no other value follows that field's marker on the label.
    - Contradictions: the GS1 serial (21) and the production date (11) win; a LOT / REF that differs from the symbol
      stays and is noted for review – makers print a LOT box that differs from the (10) of their own DataMatrix, and
      some (Optikon) encode the serial as (10): a (10) is an SN when the model read it as SN or the transcript shows it
      after a serial marker.
    Nothing decoded -> the answer is returned unchanged; `barcode` keeps what the symbols say for the UI."""
    if not f or not f.get("raw"):
        return ai
    out = dict(ai)
    out["barcode"] = {k: f[k] for k in ("gtin", "sn", "lot", "ref", "year", "raw") if f.get(k)}
    if ai.get("photo", "tem") not in LABEL_PHOTOS:
        return out
    notes, used = [], []
    text = ai.get("text") or ""
    anything = f["sn"] + f["lot"] + f["ref"] + f["gtin"] + f["plain"]
    dates = {d.replace("-", "") for d in f["prod_date"] + f["exp_date"]}
    dates |= {d[2:] for d in dates}

    def not_a(field: str, value: str) -> str:
        """What the symbols say this LOT / REF value really is (a date, the GTIN, the other field), "" if nothing."""
        norm = verify._norm(value)
        if norm in dates:
            return "ngày"
        if any(verify._norm(g).lstrip("0") in norm for g in f["gtin"]) or re.search(r"\(\d{2,4}\)", value):
            return "GTIN / chuỗi GS1"
        if field == "ref" and _find(value, f["sn"] + f["lot"]):
            return "SN / LOT"
        return ""

    for field in ("lot", "ref"):
        what = ai.get(field) and not_a(field, ai[field])
        if what:
            notes.append(f"Mã vạch: {field.upper()} AI đọc {ai[field]} là {what}, không phải {field.upper()}")
            used.append(field)
            ai = {**ai, field: ""}

    def fix(field: str, value: str, pool: list) -> str:
        hit = _find(value, pool) or _find(value, anything)
        if hit and verify._norm(hit) != verify._norm(value):
            notes.append(f"Mã vạch: {field.upper()} {hit} (AI đọc {value})")
            used.append(field)
            return hit
        return value

    def fill(field: str, found: list, key: str) -> list:
        """SN: a (21) the transcript shows, or a (10) it shows after a serial marker; LOT / REF: only a value the
        transcript shows after that field's own marker. One product, one LOT / REF, no other value after the marker."""
        if not found or not _one_product(f, key, found) or (field != "sn" and len(found) > 1):
            return []
        printed = _printed(field, text)
        if field != "sn":
            found = [v for v in found if _find(v, printed)]
        found = [v for v in found if _seen(v, text)]
        if not found or [v for v in printed if not _find(v, found)]:
            return []
        notes.append(f"Mã vạch: {field.upper()} {'; '.join(found)} (AI chưa điền)")
        used.append(field)
        return found

    def differs(field: str, value: str, decoded: list) -> None:
        if decoded and not _find(value, anything):
            notes.append(f"Mã vạch ghi {field.upper()} {'; '.join(decoded)}, khác AI đọc {value} – cần kiểm tra")

    tem = ai.get("photo", "tem") == "tem"
    if tem:
        sns = [s for s in (ai.get("sn_list") or []) if s] or ([ai["sn"]] if ai.get("sn") else [])
    else:
        sns = [ai["dropped_sn"]] if ai.get("dropped_sn") else []
    sns = [fix("sn", s, f["sn"] + f["lot"]) for s in sns]
    taken = {verify._norm(s) for s in sns}
    serial_lots = [v for v in f["lot"] if verify._norm(v) in taken or verify._marked_anywhere(v, text)]
    lots = [v for v in f["lot"] if v not in serial_lots]
    if not sns:
        sns = fill("sn", f["sn"], "sn") or fill("sn", serial_lots, "lot")
        if sns and tem:
            out["sn_marker"] = "(21)" if _find(sns[0], f["sn"]) else "(10)"
    elif len(sns) == 1 and len(f["sn"]) == 1 and not _find(sns[0], anything):
        notes.append(f"Mã vạch: SN {f['sn'][0]} (AI đọc {sns[0]})")
        used.append("sn")
        sns = list(f["sn"])
    if sns and tem:
        out["sn"], out["sn_list"] = sns[0], sns if len(sns) > 1 else []
    elif sns:
        # a label the grounding judged SN-less: the serial stays a weak candidate (app.fuse dropped_sn), not an SN
        out["dropped_sn"] = sns[0]

    lot = ai.get("lot") or ""
    if lot and _find(lot, serial_lots) and _find(lot, sns):
        notes.append(f"Mã vạch: (10) {_find(lot, serial_lots)} là SN trên tem, không phải LOT")
        used.append("lot")
        lot = ""
    elif lot:
        lot = fix("lot", lot, lots)
        differs("lot", lot, lots)
    elif lots:
        lot = "".join(fill("lot", lots, "lot"))
    out["lot"] = lot

    ref = ai.get("ref") or ""
    if ref:
        ref = fix("ref", ref, f["ref"])
        differs("ref", ref, f["ref"])
    elif f["ref"]:
        ref = "".join(fill("ref", f["ref"], "ref"))
    out["ref"] = ref

    if f.get("year") and f["year"] != (ai.get("year") or ""):
        if ai.get("year"):
            notes.append(f"Mã vạch (11): năm sản xuất {f['year']} (AI đọc {ai['year']})")
        used.append("year")
        days = [d for d in f["prod_date"] if d.startswith(f["year"])]
        out["year"] = f["year"]
        if len(days) == 1:
            out["mfg_date"] = days[0]
    if notes:
        out["check"] = "; ".join([c for c in [ai.get("check")] if c] + notes)
    if used:
        out["barcode"]["used"] = list(dict.fromkeys(used))
    return out


# ---- server-side decoding ----------------------------------------------------------------------------------------------

def _reader():
    try:
        import zxingcpp
    except ImportError:
        return None
    return zxingcpp


def _box(position, dx: int, dy: int, scale: int, w: int, h: int) -> list:
    corners = (position.top_left, position.top_right, position.bottom_left, position.bottom_right)
    xs = [p.x / scale + dx for p in corners]
    ys = [p.y / scale + dy for p in corners]
    return [round(max(0, min(xs)) / w, 4), round(max(0, min(ys)) / h, 4), round(min(w, max(xs)) / w, 4), round(min(h, max(ys)) / h, 4)]


def _views(gray):
    """(image, dx, dy, scale, whole): the photo, a contrast-equalised and a sharpened copy, and 3×3 overlapping
    half-size tiles, upscaled 2× on a compressed photo (small DataMatrix modules are then ~2 px)."""
    import cv2
    h, w = gray.shape
    yield gray, 0, 0, 1, True
    yield cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)).apply(gray), 0, 0, 1, True
    yield cv2.addWeighted(gray, 1.8, cv2.GaussianBlur(gray, (0, 0), 2), -0.8, 0), 0, 0, 1, True
    th, tw = h // 2, w // 2
    for scale in (1, 2) if max(h, w) <= UPSCALE_BELOW else (1,):
        for y in (0, th // 2, th):
            for x in (0, tw // 2, tw):
                tile = gray[y:y + th, x:x + tw]
                yield (cv2.resize(tile, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC) if scale > 1 else tile), x, y, scale, False


def decode(jpeg: bytes) -> list[dict]:
    """[{format, text, sid, box}] of the symbols in a photo; text is the plain content (FNC1 separators as GS),
    sid the symbology identifier ("]d2" GS1 DataMatrix, "]C1" GS1-128, "]Q1" QR…), box fractions of the photo."""
    zx = _reader()
    if zx is None or not jpeg:
        return []
    import numpy as np
    from PIL import Image, ImageOps
    try:
        with Image.open(io.BytesIO(jpeg)) as im:
            gray = np.asarray(ImageOps.exif_transpose(im).convert("L"))
    except Exception:
        return []
    h, w = gray.shape
    formats = zx.BarcodeFormat.NONE
    for name in FORMATS:
        formats |= getattr(zx.BarcodeFormat, name)
    found = {}
    for view, dx, dy, scale, whole in _views(gray):
        for r in zx.read_barcodes(view, formats=formats, text_mode=zx.TextMode.Plain, try_downscale=whole):
            if r.valid and r.text and r.text not in found:
                found[r.text] = {"format": r.format.name, "text": r.text, "sid": r.symbology_identifier,
                                 "box": _box(r.position, dx, dy, scale, w, h)}
    return list(found.values())
