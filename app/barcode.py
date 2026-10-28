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


