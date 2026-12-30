"""Fill one certificate row from the label photos assigned to it: the exact values to print, or flags.

Print order: Model, REF/LOT codes in label order, SN and year of manufacture, when present. A row may
hold several REF/LOT (or REF/SN) pairs of different sub-parts: they are kept together in `pairs`.
A value is printed only when
  (a) a decoded barcode gives it (app.barcode fields(): {gtin, lot, sn, ref, year}, stored on the photo or its ai as "barcode"),
  (b) 2+ photos read it character for character, or
  (c) one clear read agrees with the request (a code the row, its parents or the machine list) or with the format of the
      row's values confirmed by (a)/(b) (same length and letter/digit shape, same first half: PS0744 -> PS0745);
otherwise it goes to `flags`, its candidates to `candidates`. Reads equal up to look-alike characters (O/0, I/1, S/5, B/8…)
are one value: the majority of the photos wins, a tie is settled by the confirmed values' format or flagged.
A model / REF counts only when the photo's transcript prints it, and is suspect when the maker of the request line that lists
it contradicts the photo's maker or the row's maker (the vision prompt's candidate list gets copied onto labels).
The number of distinct serials is checked against the row's quantity; the year must be printed (mfg date, GS1 (11), MFG)
and is never in the future.
"""
import re
import time
from collections import Counter, defaultdict
from typing import Iterable, List, Optional, TypedDict

from . import sequence, verify
from .certdraft import LabelFields
from .label_codes import code_lines

FOLD = verify.LOOKALIKE
LOOK = set("ODQILSBZG0125896")
CLEAR = 0.6
VALUE = re.compile(r"[0-9A-Za-z][0-9A-Za-z./-]*[0-9A-Za-z]|[0-9A-Za-z]")
LEAD = re.compile(r"(?i)^\s*(?:N[O0º°]\.?|NUMBER|#)?\s*[.:：#=-]?\s*")
MARKS = {
    "ref": re.compile(r"(?i)(?<![0-9A-Za-z])(?:REF|CAT(?:ALOG(?:UE)?)?\.?\s*(?:NO|#)|ART(?:ICLE)?\.?\s*NO)(?![0-9A-Za-z])"),
    "lot": re.compile(r"(?i)(?<![0-9A-Za-z])(?:LOT|BATCH)(?![0-9A-Za-z])"),
    "sn": verify.SN_MARKER,
    "model": re.compile(r"(?i)(?<![0-9A-Za-z])(?:MODEL[LO]?|MOD\.|TYPE(?=\s*:)|TYP(?=\s*:)|KÝ\s*MÃ\s*HIỆU|KIỂU)(?![0-9A-Za-z])|型号|型式"),
}
# a photo of paperwork the AI called a label (configuration sheet, factory inspection certificate, manual page): its
# "Model:" echoes the document, not the device's label
DOCUMENT = re.compile(r"(?i)certif(?:y|icate)|operator'?s\s+manual|user\s+manual|cam\s+kết|cung\s+cấp\s+(?:bao\s+gồm|kèm)|"
                      r"hãng,\s*nước\s+chủ\s+sở\s+hữu|cơ\s+sở\s+sản\s+xuất|số\s+lượng\s*:")
WORDS = {"REF", "LOT", "SN", "NO", "MODEL", "BATCH", "SERIAL", "NUMBER", "CAT", "TYPE", "QTY", "MFG", "EXP", "UDI", "GTIN", "PN"}
GS1_FIELD = {"10": "lot", "21": "sn", "240": "ref"}
EXPIRY = re.compile(r"(?i)(EXP|USE\s*BY|USE\s*BEFORE|\(17\)|HSD|HẠN|VALID|BEST\s*BEFORE|有效期|使用期限)[^0-9]{0,12}$")
MFG = re.compile(r"(?i)(MFG|MFD|MANUFACTURED|MANUFACTURING|MANUFACTURE\s*DATE|DATE\s*OF\s*MANUFACTURE|PROD(?:UCTION)?\.?\s*DATE|"
                 r"NSX|NGÀY\s*SX|NGÀY\s*SẢN\s*XUẤT|NĂM\s*SẢN\s*XUẤT|NĂM\s*SX|HERSTELLDATUM|FECHA\s*DE\s*FABRICACI[ÓO]N|"
                 r"DATA\s*DI\s*FABBRICAZIONE|生产日期|製造年月日?|製造日|\(11\)|🏭|⌂|\uE000)[^0-9]{0,12}$")
# a sterile pack always prints its expiry (hourglass), often as its only bare date: there a bare date gives no year
STERILE = re.compile(r"(?i)(?<![A-Z])(STERILE|STERILIZED|STERILISED|TIỆT\s*TRÙNG|STERIL)(?![A-Z])")
FULL_DATE = re.compile(r"(?<![0-9A-Za-z-])(?:((?:19|20)\d\d)[-./](\d{1,2})(?:[-./]\d{1,2})?|\d{1,2}[-./](\d{1,2})[-./]((?:19|20)\d\d))(?![0-9A-Za-z-])")
DATE = re.compile(r"(?<!\d)((?:19|20)\d\d)(?:[-./](\d{1,2}))?(?!\d)|(?<!\d)\d{1,2}[-./]((?:19|20)\d\d)(?!\d)")
USE_WITH = re.compile(r"(?i)(use\s+(only\s+)?with|for\s+use\s+with|compatible|suitable\s+for|to\s+be\s+used\s+with|chỉ\s+dùng\s+với|"
                      r"utilizzare\s+(solo\s+)?con|nur\s+mit|uniquement\s+avec)")
BULLET = re.compile(r"^\s*[-–•*·]\s*")
PACKAGE = re.compile(r"(?i)kiện\s*hàng\s*(?:số)?\s*[:：]?\s*\d+\s*/\s*\d+|\b(?:carton|case|package|box)\s*(?:no\.?)?\s*[:：]?\s*\d+\s*(?:/|of)\s*\d+")
CODE_LINE = re.compile(r"(?i)(model|ký mã hiệu|kí mã hiệu|ky ma hieu|mã hiệu|\bref\b|mã sản phẩm|cat\.?\s*no)[^:：\n]{0,20}[:：]\s*([^\n]+)")
MAKER_LINE = re.compile(r"(?i)(?:nhãn hiệu|hãng\s*(?:sx|sản xuất)[^:：\n]{0,30}|hãng)\s*[:：]?\s*([^\n(),;]+)")
GENERIC = {"CO", "LTD", "INC", "GMBH", "SPA", "S.P.A", "CORP", "CORPORATION", "COMPANY", "MEDICAL", "TECHNOLOGY", "GROUP", "LLC",
           "THE", "AND", "INTERNATIONAL", "INDUSTRIES", "SYSTEMS", "NƯỚC", "CHỦ", "SỞ", "HỮU", "CƠ", "SẢN", "XUẤT"}


class Pair(TypedDict, total=False):
    ref: str
    lot: List[str]
    sn: List[str]


def _n(text: str) -> str:
    return re.sub(r"[^0-9A-Z]", "", (text or "").upper())


def _fold(n: str) -> str:
    return n.translate(FOLD)


def _shape(n: str) -> str:
    return "".join("9" if c.isdigit() else "A" for c in n)


def _this_year() -> int:
    return time.localtime().tm_year


# ---------- the request: codes and makers ----------

def _maker_words(text: str) -> set:
    return {w for w in re.findall(r"[A-ZÀ-Ỹ][A-ZÀ-Ỹ0-9.&-]{2,}", (text or "").upper()) if w not in GENERIC}


def same_maker(a: str, b: str) -> Optional[bool]:
    """None when either maker is unknown; makers match on a word sharing its first 4 letters ("OPTIKUM" ~ "Optikon")."""
    wa, wb = _maker_words(a), _maker_words(b)
    if not wa or not wb:
        return None
    return any(x[:4] == y[:4] or x.startswith(y) or y.startswith(x) for x in wa for y in wb)


def _codes(lines: Iterable[str]) -> set:
    out = set()
    for line in lines:
        for m in CODE_LINE.finditer(line or ""):
            value = re.sub(r"\(.*?\)", "", m.group(2))
            for part in [value] + re.split(r"[;,]+|\s+/\s+", value):
                if len(_n(part)) >= 3:
                    out.add(_fold(_n(part)))
    return out


def _maker(lines: Iterable[str]) -> str:
    for line in lines:
        m = MAKER_LINE.search(line or "")
        if m and _maker_words(m.group(1)):
            return m.group(1).strip()
    return ""


def catalog(machine: dict) -> list[dict]:
    """[{"node", "codes", "maker", "chain"}] for the machine and every row under it; a row without its own maker inherits
    its parent's ("(integrated into the main unit)"). chain: ids of the row and its parents."""
    lines = [machine.get("title") or ""] + list(machine.get("lines") or [])
    top = {"node": machine, "codes": _codes(lines), "maker": _maker(machine.get("lines") or []), "chain": [id(machine)]}
    out = [top]

    def walk(nodes, parent):
        for node in nodes or []:
            own = [node.get("text") or ""] + list(node.get("lines") or [])
            entry = {"node": node, "codes": _codes(own), "maker": _maker(own) or parent["maker"], "chain": parent["chain"] + [id(node)]}
            out.append(entry)
            walk(node.get("children"), entry)

    walk(machine.get("children"), top)
    return out


# ---------- one photo -> label segments ----------

def _value(field: str, rest: str) -> str:
    rest = re.sub(r"^\s*/[^:：]{0,25}[:：]", "", rest)
    rest = LEAD.sub("", rest)
    if field == "model":
        stop = min([m.start() for rx in MARKS.values() for m in rx.finditer(rest)] + [len(rest)])
        words = re.split(r"\s+", re.split(r"\s{2,}|[;,|]", rest[:stop])[0].strip())[:4]
        value = " ".join(w for w in words if w).strip(" .:-")
        return value if len(_n(value)) >= 2 and _n(value) not in WORDS else ""
    m = VALUE.match(rest)
    value = m.group(0) if m else ""
    if _n(value) in WORDS or len(_n(value)) < (3 if field == "ref" else 4):
        return ""
    if field in ("lot", "sn") and not re.search(r"\d", value):
        return ""
    return value


def marked(text: str, gs1: bool = True) -> list[tuple[str, str]]:
    """(field, raw value) in reading order: values after REF / LOT / SN / Model markers (a marker alone on its line takes
    the next line) and GS1 (10) (21) (240). Codes listed under "Use only with …" name other devices and are skipped."""
    out = []
    lines = re.split(r"[\n|]", text or "")
    skip = set()
    for k, line in enumerate(lines):
        if USE_WITH.search(line):
            skip.add(k)
            for step in (1, -1):
                j = k + step
                while 0 <= j < len(lines) and (BULLET.match(lines[j]) or not lines[j].strip()):
                    skip.add(j)
                    j += step
    for k, line in enumerate(lines):
        if k in skip:
            continue
        hits = []
        for field, rx in MARKS.items():
            for m in rx.finditer(line):
                if field == "sn" and line[m.start():m.end()] == "(21)":
                    continue
                value = _value(field, line[m.end():])
                alone = not LEAD.sub("", line[m.end():]).strip() and not line[:m.start()].strip(" 0123456789xX")
                for nxt in lines[k + 1:k + 3] if not value and alone else []:
                    if any(rx2.search(nxt) for rx2 in MARKS.values()):
                        break
                    value = _value(field, nxt)
                    if value and not (field != "sn" and _gtin(_n(value))):
                        break
                    value = ""
                if value:
                    hits.append((m.start(), field, value))
        if gs1:
            for m in verify.GS1.finditer(line):
                if m.group(1) in GS1_FIELD and len(_n(m.group(2))) >= 3:
                    hits.append((m.start(), GS1_FIELD[m.group(1)], m.group(2)))
        out += [(f, v) for _, f, v in sorted(hits)]
    return out


def _gtin(key: str) -> bool:
    """A UPC / EAN / GTIN: 12-14 digits with a valid GS1 check digit."""
    if not (key.isdigit() and 12 <= len(key) <= 14):
        return False
    body = [int(c) for c in key[:-1]][::-1]
    return (10 - sum(d * (3 if i % 2 == 0 else 1) for i, d in enumerate(body)) % 10) % 10 == int(key[-1])


def _year_of(value: str) -> str:
    m = re.fullmatch(r"\s*((?:19|20)\d\d)\b.*", value or "")
    return m.group(1) if m else ""


def _symbol_date(ai: dict, text: str) -> str:
    """The year of a date printed next to the factory symbol, which a transcript cannot show: the AI's mfg_date counts only
    when the label prints it as a full date (with its month) on a line of its own, it is the label's only unmarked full
    date (with two, one is the expiry hourglass), and no expiry, LOT or SN reading claims it."""
    raw = (ai.get("mfg_date") or "").strip()
    if not FULL_DATE.fullmatch(raw) or raw == (ai.get("exp_date") or "").strip() or STERILE.search(text) or DOCUMENT.search(text):
        return ""
    if any(_n(raw) and _n(raw) in _n(ai.get(k) or "") for k in ("lot", "sn")):
        return ""
    lines = [line.strip() for line in re.split(r"[\n|]", text)]
    unmarked = [line for line in lines if FULL_DATE.fullmatch(line)]
    if len(unmarked) != 1 or _n(unmarked[0]) != _n(raw):
        return ""
    at = text.find(unmarked[0])
    if EXPIRY.search(text[max(0, at - 40):at].rstrip()) or verify.gs1(text).get("17"):
        return ""
    m = FULL_DATE.fullmatch(raw)
    return m.group(1) or m.group(4)


def years(ai: dict) -> set:
    """Manufacturing years the label states explicitly: GS1 (11)YYMMDD, a date after a manufacturing marker (MFG, Mfd, Date
    of manufacture, NSX, Year of manufacture…), or the date beside the factory symbol (_symbol_date). Expiry dates, LOT / SN values
    that look like dates, a bare year and undated labels give none; never a future year."""
    text = ai.get("text") or ""
    now, out = _this_year(), set()
    date = re.fullmatch(r"(\d{2})(\d{2})\d{2}", verify.gs1(text).get("11", ""))
    if date and 1 <= int(date.group(2)) <= 12:
        out.add("20" + date.group(1))
    for m in DATE.finditer(text):
        before = text[max(0, m.start() - 40):m.start()]
        if MFG.search(before) and not EXPIRY.search(before):
            out.add(m.group(1) or m.group(3))
    symbol = _symbol_date(ai, text)
    if symbol:
        out.add(symbol)
    return {y for y in out if 1990 <= int(y) <= now}


def _printed(value: str, text: str) -> bool:
    target = _n(value)
    return bool(target) and any(verify._span_hits(target, line, fold=True) for line in re.split(r"[\n|]", text or ""))


def _own_lot(key: str, seg: dict, printed: set) -> bool:
    """A decoded (10) LOT is the label's LOT unless the label prints a different numbering after its LOT marker (a printed
    LOT is kept when the barcode is only a look-alike / one-slip variant of it: then the barcode corrects the read)."""
    if key not in seg["bar"]["lot"]:
        return False
    return any(_fold(key) == _fold(p) or verify._lev_at_most(key, p, 2) for p in printed)


def _barcodes(photo: dict) -> list[dict]:
    """The photo's decoded symbols as {ref, lot, sn, year} dicts: app.barcode.fields() output (its per-symbol "items" keep
    which LOT goes with which REF), the lists barcode.reconcile stores as ai["barcode"], or plain dicts."""
    found = photo.get("barcode") or (photo.get("ai") or {}).get("barcode") or []
    out = []
    for b in [found] if isinstance(found, dict) else found:
        if not isinstance(b, dict):
            continue
        if b.get("items"):
            out += [{**i, "year": i.get("year") or str(i.get("prod_date") or "")[:4]} for i in b["items"] if isinstance(i, dict)]
            continue
        lists = {k: v for k, v in b.items() if k in ("ref", "lot", "sn") and isinstance(v, list)}
        if not lists:
            out.append(b)
            continue
        if all(len(v) <= 1 for v in lists.values()):
            out.append({**{k: (v[0] if v else "") for k, v in lists.items()}, "year": b.get("year") or ""})
        else:
            out += [{k: value} for k, values in lists.items() for value in values] + [{"year": b.get("year") or ""}]
    return out


def _split(value: str) -> list[str]:
    return verify.split_sns(value) or ([value] if _n(value) else [])


def _not_code(raw: str, text: str, field: str = "") -> bool:
    """A date ("2026", "2026-01-14", "026-09-30", the GS1 (11)/(17) YYMMDD) or the GTIN / a misread of it ((01) glued in
    front) is never a REF / LOT / SN; neither is a UPC / EAN (valid check digit) as a REF / LOT."""
    key = _n(raw)
    fields = verify.gs1(text)
    if re.fullmatch(r"(19|20)\d\d((0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01]))?", key) or key in {_n(fields.get(ai)) for ai in ("11", "17", "13", "15")}:
        return True
    if re.fullmatch(r"\s*\d{2,4}\s*[-./]\s*\d{1,2}\s*[-./]\s*\d{1,2}\s*", raw or "") or (field in ("ref", "lot") and _gtin(key)):
        return True
    if re.fullmatch(r"\d{6}", key) and int(key[2:4]) in range(1, 13) and re.search(rf"20{key[:2]}\D?{key[2:4]}\D?{key[4:]}", text):
        return True
    gtins = [_n(v) for ai, v in fields.items() if ai == "01"]
    return key.isdigit() and len(key) >= 12 and any(verify._lev_at_most(key, g, 3) or verify._lev_at_most(key, "01" + g, 3) for g in gtins)


def _model_ok(value: str, text: str) -> bool:
    """A model counts only when the photo's own label prints it in its model field (after Model / Mod. / Type: / Product code…). A product name or series heading ("YC-200" over "OPHTHALMIC YAG LASER SYSTEM"), a REF / SN the AI put in the
    model field, a model the request or the candidate list names, and a "Model:" on paperwork are no model."""
    key = _fold(_n(value))
    if not key or DOCUMENT.search(text):
        return False
    return any(f == "model" and _fold(_n(v)) == key for f, v in marked(text))


def _segments(photo: dict, pos: int, request: set = frozenset()) -> list[dict]:
    """The labels one photo shows, as segments {field: {norm: raw}}; a new REF in the transcript starts a new segment."""
    ai = photo.get("ai") or {}
    text = ai.get("text") or ""
    try:
        conf = float(ai.get("confidence", 1) if ai.get("confidence") is not None else 1)
    except (TypeError, ValueError):
        conf = 0.0
    base = {"img": photo.get("id") or photo.get("filename"), "pos": pos, "maker": ai.get("maker") or "", "text": text,
            "clear": conf >= CLEAR and "kiểm tra" not in (ai.get("check") or ""), "bar": defaultdict(set)}
    new = lambda: {**base, "bar": defaultdict(set), "unmarked_model": set(), **{f: {} for f in ("ref", "lot", "sn", "model")}}  # noqa: E731
    segs = [new()]
    paper = bool(DOCUMENT.search(text))
    confirmed = {_n(v) for v in (ai.get("sn_list") or [ai.get("sn") or ""])}
    for field, value in marked(text):
        if ai.get("pixel_checked") and field in ("sn", "ref", "lot"):
            if _n(value) not in (confirmed if field == "sn" else {_n(ai.get(field) or "")}):
                continue
        if field == "model" and paper:
            continue
        seg = segs[-1]
        if field == "ref" and seg["ref"] and _fold(_n(value)) not in {_fold(k) for k in seg["ref"]}:
            seg = new()
            segs.append(seg)
        seg[field].setdefault(_n(value), value)

    def home(field: str, value: str, ref: str = "") -> dict:
        key = _n(value)
        for seg in segs:
            if key in seg[field]:
                return seg
        for seg in segs:
            if ref and _n(ref) in seg["ref"]:
                return seg
        return segs[0]

    ref = (ai.get("ref") or "").strip()
    refs = {_n(v) for f, v in marked(text) if f == "ref"}
    if _n(ref) and (not text.strip() or _n(ref) in refs or (_fold(_n(ref)) in request and _printed(ref, text))):
        home("ref", ref)["ref"].setdefault(_n(ref), ref)
    for value in _split(ai.get("lot") or ""):
        home("lot", value, ref)["lot"].setdefault(_n(value), value)
    for value in [s for s in ai.get("sn_list") or [] if s] or ([ai["sn"]] if ai.get("sn") else []):
        home("sn", value, ref)["sn"].setdefault(_n(value), value)
    model = (ai.get("model") or "").strip()
    if _n(model) and _model_ok(model, text):
        home("model", model, ref)["model"].setdefault(_n(model), model)
    elif _n(model):
        segs[0]["unmarked_model"].add(model)
    codes = _barcodes(photo)
    barcode_refs = {_n(c["ref"]) for c in codes if c.get("ref")}
    barcode_lots = {_n(c["lot"]) for c in codes if c.get("lot")}
    for code in codes:
        # A symbol names its own REF. Separate symbols (or unpaired barcode lists)
        # must not all inherit the first label's LOT and serials.
        key = _n(code.get("ref"))
        seg = home("ref", key or ref, key or ref)
        if len(barcode_refs) > 1 or len(barcode_lots) > 1:
            lot = _n(code.get("lot"))
            seg = next((s for s in segs if (key in s["ref"] if key else not s["ref"])
                        and (lot in s["lot"] if lot else not s["lot"])), None)
            if seg is None:
                seg = new()
                segs.append(seg)
        for field in ("ref", "lot", "sn"):
            if _n(code.get(field)):
                seg[field].setdefault(_n(code[field]), str(code[field]).strip())
                seg["bar"][field].add(_n(code[field]))
    printed_lots = {_n(v) for f, v in marked(text, gs1=False) if f == "lot"}
    for seg in segs:
        for field in ("ref", "lot", "sn"):
            for key in [k for k, raw in seg[field].items() if k not in seg["bar"][field] and _not_code(raw, text, field)]:
                seg[field].pop(key)
        if seg["lot"].keys() & printed_lots:
            for key in [k for k in seg["lot"] if k not in printed_lots and not _own_lot(k, seg, printed_lots)]:
                seg["lot"].pop(key)
        for field in ("ref", "lot", "sn"):
            keys = list(seg[field])
            for key in keys:
                inner = any(key != other and key in other for other in keys)
                if inner or (field == "sn" and verify.placeholder(key)) or (field != "ref" and key in seg["ref"]):
                    seg[field].pop(key, None)
        for key in list(seg["lot"]):
            if key in seg["sn"]:
                seg["lot"].pop(key)
        codes = {k for f in ("ref", "lot", "sn") for k in seg[f]}
        for key in [k for k in seg["model"] if k in codes]:
            seg["model"].pop(key)
    return [s for s in segs if any(s[f] for f in ("ref", "lot", "sn", "model"))]


def is_label(photo: dict) -> bool:
    """A device label: not a shipping / package label ("Package: 1/6"), a sheet or an overview."""
    ai = verify.stored_photo(photo.get("ai") or {})
    text = ai.get("text") or ""
    if ai.get("photo", "tem") not in sequence.LABEL_PHOTOS or verify._is_shipping(text) or PACKAGE.search(text):
        return False
    return not sequence.is_paper(ai)


# ---------- consensus ----------

def _fits(value: str, siblings: Iterable[str]) -> bool:
    """Same length and letter/digit shape as a confirmed sibling, sharing its first half (PS0745 next to PS0744)."""
    for s in siblings:
        if s != value and len(s) == len(value) and _shape(s) == _shape(value):
            common = next((i for i, (a, b) in enumerate(zip(s, value)) if a != b), len(s))
            if common >= max(2, len(value) // 2):
                return True
    return False


def _class_ok(value: str, siblings: Iterable[str]) -> Optional[bool]:
    """False when a look-alike character of value is a digit where every same-length sibling has a letter (or the
    reverse), unless its neighbours are all of its own class (then the sibling is the odd one: Y2051179 beside Y2O51178);
    None when no sibling has value's length."""
    same = [s for s in siblings if len(s) == len(value) and s != value]
    if not same:
        return None
    for i, c in enumerate(value):
        classes = {s[i].isdigit() for s in same}
        if c in LOOK and len(classes) == 1 and c.isdigit() != classes.pop():
            near = {x.isdigit() for x in value[max(0, i - 1):i] + value[i + 1:i + 2]}
            if near != {c.isdigit()}:
                return False
    return True


def _decide(variants: dict, siblings: list[str], request: set) -> tuple[str, str]:
    """(value, rule) for one cluster of reads equal up to look-alike characters; value "" when nothing can be printed.
    variants: norm -> {"photos": set, "bar": bool, "clear": bool}."""
    bar = [v for v, d in variants.items() if d["bar"]]
    if len(bar) == 1:
        return bar[0], "a"
    if bar:
        return "", ""
    count = {v: len(d["photos"]) for v, d in variants.items()}
    top = max(count.values())
    tops = [v for v in variants if count[v] == top]
    if len(tops) > 1:
        tops = [v for v in tops if _class_ok(v, siblings)] if any(_class_ok(v, siblings) is not None for v in tops) else tops
        if len(tops) != 1:
            return "", ""
    value = tops[0]
    if top >= 2:
        return (value, "b") if _class_ok(value, siblings) is not False else ("", "")
    clear = variants[value]["clear"]
    if clear and len(variants) == 1 and (_fold(value) in request or _fits(value, siblings)):
        return value, "c"
    if clear and len(variants) > 1 and _class_ok(value, siblings) and _fits(value, siblings):
        return value, "c"
    return "", ""


def _clusters(reads: list[tuple[str, dict]], length_free: bool = False) -> list[dict]:
    """Group reads (norm, segment) into look-alike clusters: norm -> {"photos", "bar", "clear", "raw", "pos"}."""
    out = {}
    for key, seg, raw, bar in reads:
        group = out.setdefault(_fold(key), {})
        d = group.setdefault(key, {"photos": set(), "bar": False, "clear": False, "raw": Counter(), "pos": seg["pos"]})
        d["photos"].add(seg["img"])
        d["bar"] = d["bar"] or bar
        d["clear"] = d["clear"] or seg["clear"] or bar
        d["raw"][raw] += 1
        d["pos"] = min(d["pos"], seg["pos"])
    return list(out.values())


def _raw(d: dict) -> str:
    return max(d["raw"], key=lambda r: (d["raw"][r], len(r)))


def _reads(segs: list[dict], field: str) -> list[tuple]:
    return [(k, s, raw, k in s["bar"][field]) for s in segs for k, raw in s[field].items()]


# ---------- pairs ----------

def _pairs(segs: list[dict]) -> list[list[dict]]:
    """Segments of the same physical label: same REF up to look-alikes, or a shared LOT / SN when the REFs could be one
    misread (one character apart) or one side has none. REF-less segments join the only pair."""
    parent = list(range(len(segs)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    folds = [{_fold(k) for k in s["ref"]} for s in segs]
    # A common LOT is not evidence of a typo when both REFs have independent proof.
    proven = {_fold(key) for cluster in _clusters(_reads(segs, "ref")) for key, data in cluster.items()
              if data["bar"] or len(data["photos"]) >= 2}
    roots = [refs & proven for refs in folds]

    def join(i, j):
        a, b = find(i), find(j)
        if roots[a] and roots[b] and roots[a].isdisjoint(roots[b]):
            return
        parent[b] = a
        roots[a].update(roots[b])

    for i, a in enumerate(segs):
        for j in range(i + 1, len(segs)):
            b = segs[j]
            if folds[i] & folds[j]:
                join(i, j)
                continue
            shared = any(len(k) >= 5 and (k in b["lot"] or k in b["sn"]) for k in list(a["lot"]) + list(a["sn"]))
            close = not folds[i] or not folds[j] or any(verify._lev_at_most(x, y, 1) for x in folds[i] for y in folds[j])
            if shared and close:
                join(i, j)
    groups = defaultdict(list)
    for i, s in enumerate(segs):
        groups[find(i)].append(s)
    with_ref = [g for g in groups.values() if any(s["ref"] for s in g)]
    loose = [g for g in groups.values() if not any(s["ref"] for s in g)]
    if len(with_ref) <= 1:
        merged = (with_ref[0] if with_ref else []) + [s for g in loose for s in g]
        return [sorted(merged, key=lambda s: s["pos"])] if merged else []
    return sorted(with_ref, key=lambda g: min(s["pos"] for s in g)) + ([[s for g in loose for s in g]] if loose else [])


# ---------- the row ----------

def _qty(node: dict) -> Optional[int]:
    n = (node.get("qty") or {}).get("n")
    try:
        return int(n) if n and float(n) == int(n) else None
    except (TypeError, ValueError):
        return None


def _suspect(value: str, seg: dict, entries: list[dict], row_maker: str) -> str:
    """Why a model / REF read looks copied from the request's candidate list: the request line listing it belongs to a
    maker the row's maker contradicts, or the photo shows another maker of the request (a misread maker that names no
    maker of the request proves nothing)."""
    key = _fold(_n(value))
    owners = [e for e in entries if key in e["codes"]]
    makers = [e["maker"] for e in owners if e["maker"]]
    if not owners or len(makers) < len(owners):
        return ""
    known = {e["maker"] for e in entries if e["maker"]}
    if seg["maker"] and not any(same_maker(seg["maker"], m) for m in makers) and any(same_maker(seg["maker"], m) for m in known):
        return f"hãng trên tem “{seg['maker']}” khác hãng của mã này trong yêu cầu ({makers[0]})"
    if row_maker and not any(same_maker(row_maker, m) is not False for m in makers):
        return f"mã này thuộc hãng {makers[0]} trong yêu cầu, dòng này của hãng {row_maker}"
    return ""


def _near_request(key: str, request: set) -> str:
    """The request code a model / REF read misses by one character (VRID for Virid): a misread, never printed as is."""
    f = _fold(key)
    if len(f) < 4 or f in request:
        return ""
    return next((c for c in sorted(request) if len(c) >= 4 and verify._lev_at_most(f, c, 1)), "")


def _check_count(pairs: list[dict], units: Optional[int], flags: list) -> None:
    """Distinct serials against the quantity: a surplus first drops lone reads accepted on format alone, then flags."""
    if not units or not any(p["sn"] for p in pairs):
        return
    accepted = [(pair, item) for pair in pairs for item in pair["sn"] if item[1]]
    counts = Counter(item[1] for _, item in accepted)
    if len(counts) > units:
        weak = sorted([a for a in accepted if a[1][2] == "c" and counts[a[1][1]] == 1],
                      key=lambda a: len(a[1][0][a[1][1]]["photos"]))
        for pair, item in weak[:len(counts) - units]:
            pair["sn"][pair["sn"].index(item)] = (item[0], "", "surplus")
            del counts[item[1]]
            flags.append(f"SN {_raw(item[0][item[1]])}: chỉ 1 ảnh đọc và dòng đã có nhiều SN hơn số lượng ({units}) – kiểm tra")
        if len(counts) > units:
            flags.append(f"Đọc được {len(counts)} SN nhưng số lượng là {units} – có thể chụp nhầm tem khác, kiểm tra")
    if len(counts) < units:
        flags.append(f"Chỉ xác định được {len(counts)}/{units} SN theo số lượng – kiểm tra các tem còn thiếu")


def _by_lot(pair: Pair, segments: list[dict]) -> list[Pair]:
    """Recover observed LOT/SN links after consensus grouped all reads of one REF."""
    if len(pair["lot"]) < 2 or not pair["sn"]:
        return [pair]
    lots = {_fold(_n(v)): v for v in pair["lot"]}
    owners = defaultdict(set)
    for seg in segments:
        seen = {lots[_fold(k)] for k in seg["lot"] if _fold(k) in lots}
        if len(seen) == 1:
            for sn in seg["sn"]:
                owners[_fold(sn)].update(seen)
    groups = [Pair(ref=pair["ref"], lot=[lot], sn=[s for s in pair["sn"] if lot in owners[_fold(_n(s))]])
              for lot in pair["lot"]]
    loose = [s for s in pair["sn"] if not owners[_fold(_n(s))]]
    if loose:
        groups.append(Pair(ref=pair["ref"], lot=[], sn=loose))
    return groups


def row_fields(photos: list[dict], row: dict, machine: dict, others: Iterable[dict] = ()) -> LabelFields:
    """The values to print for one certificate row from the label photos assigned to it (image dicts with their "ai").
    row / machine: CertDraft nodes (row is the machine itself for the machine's own label).
    others: the certificate's other machines, to catch a model / REF copied from them.
    Returns LabelFields plus "pairs" (when the row has several REF pairs) and "candidates" {field: [values not printed]}."""
    entries = catalog(machine)
    for other in others or []:
        entries += catalog(other)
    mine = next((e for e in entries if e["node"] is row), entries[0])
    chain = set(mine["chain"])
    request = set().union(*[e["codes"] for e in entries if id(e["node"]) in chain])
    row_maker = mine["maker"]

    flags, candidates = [], defaultdict(list)
    segs, year_reads = [], []
    for pos, photo in enumerate(sequence.order([p for p in photos if p.get("ai") and is_label(p)])):
        found = _segments(photo, pos, request)
        segs += found
        img = photo.get("id") or photo.get("filename")
        bar_years = {str(b.get("year"))[:4] for b in _barcodes(photo) if _year_of(str(b.get("year") or ""))}
        bar_years = {y for y in bar_years if int(y) <= _this_year()}
        clear = bool(found) and found[0]["clear"]
        for y in years(photo["ai"]) | bar_years:
            year_reads.append((y, {"img": img, "pos": pos, "clear": clear}, y, y in bar_years))

    for seg in segs:
        for field in ("model", "ref"):
            for key, raw in list(seg[field].items()):
                why = _suspect(raw, seg, entries, row_maker)
                if why:
                    seg[field].pop(key)
                    flags.append(f"{'Model' if field == 'model' else 'REF'} {raw}: nghi AI chép từ danh sách – {why}")
                    candidates[field].append(raw)

    def decide_all(groups: list[list[dict]], siblings: dict) -> list[dict]:
        out = []
        for group in groups:
            pair = {}
            for field in ("ref", "lot", "sn"):
                pair[field] = []
                for cluster in _clusters(_reads(group, field)):
                    value, rule = _decide(cluster, [s for s in siblings.get(field, []) if s not in cluster], request)
                    pair[field].append((cluster, value, rule))
            out.append(pair)
        return out

    groups = _pairs(segs)
    first = decide_all(groups, {})
    confirmed = defaultdict(list)
    for pair in first:
        for field, items in pair.items():
            confirmed[field] += [v for _, v, rule in items if rule in ("a", "b")]
    decided = decide_all(groups, confirmed)

    sn_values = {v for pair in decided for _, v, _ in pair["sn"] if v}
    for pair in decided:
        for key in [k for k in pair["lot"] if k[1] in sn_values]:
            pair["lot"].remove(key)

    units = _qty(row)
    _check_count(decided, units, flags)

    names = {"ref": "REF", "lot": "LOT", "sn": "SN"}
    pairs_out = []
    for pi, pair in enumerate(decided):
        out = Pair(ref="", lot=[], sn=[])
        for field in ("ref", "lot", "sn"):
            items = sorted(pair[field], key=lambda it: min(d["pos"] for d in it[0].values()))
            for cluster, value, rule in items:
                near = _near_request(value, request) if value and field == "ref" else ""
                if near:
                    flags.append(f"REF {_raw(cluster[value])}: lệch 1 ký tự so với mã trong yêu cầu – kiểm tra")
                    candidates["ref"].append(_raw(cluster[value]))
                    continue
                if value:
                    if field == "ref":
                        if out["ref"]:
                            flags.append(f"REF: một tem đọc ra nhiều REF ({out['ref']}, {_raw(cluster[value])}) – kiểm tra")
                            candidates["ref"].append(_raw(cluster[value]))
                            continue
                        out["ref"] = _raw(cluster[value])
                    else:
                        out[field].append(_raw(cluster[value]))
                    continue
                candidates[field] += [_raw(d) for d in cluster.values()]
                if rule == "surplus":
                    continue
                seen = ", ".join(f"{_raw(d)} ({len(d['photos'])} ảnh)" for d in sorted(cluster.values(), key=lambda d: -len(d["photos"])))
                why = "các ảnh đọc khác nhau" if len(cluster) > 1 else "chỉ 1 ảnh đọc, không khớp yêu cầu hay dạng các giá trị cùng dòng"
                flags.append(f"{names[field]} chưa chắc chắn ({why}): {seen}")
        orphan = len(decided) > 1 and not any(s["ref"] for s in groups[pi])
        if orphan:
            for field in ("lot", "sn"):
                for value in out[field]:
                    flags.append(f"{names[field]} {value}: không rõ thuộc REF nào trong dòng – kiểm tra")
                # Keep independent lists when none of the REFs carries that field.
                # A stray extra read among established groups still needs review.
                if any(p[field] for p in pairs_out):
                    candidates[field].extend(out[field])
                    out[field] = []
        if out["ref"] or out["lot"] or out["sn"]:
            pairs_out.extend(_by_lot(out, groups[pi]))

    models = []
    for cluster in _clusters(_reads(segs, "model")):
        value, rule = _decide(cluster, [], request)
        if value and _near_request(value, request):
            flags.append(f"Model {_raw(cluster[value])}: lệch 1 ký tự so với model trong yêu cầu – kiểm tra")
            candidates["model"].append(_raw(cluster[value]))
        elif value:
            models.append((_raw(cluster[value]), value))
        else:
            seen = ", ".join(f"{_raw(d)} ({len(d['photos'])} ảnh)" for d in cluster.values())
            flags.append(f"Model chưa chắc chắn: {seen}")
            candidates["model"] += [_raw(d) for d in cluster.values()]
    if len(models) > 1:
        listed = [m for m in models if _fold(m[1]) in request]
        if len(listed) != 1:
            flags.append(f"Tem có nhiều model khác nhau: {', '.join(m[0] for m in models)} – kiểm tra")
            candidates["model"] += [m[0] for m in models]
            models = []
        else:
            for m in models:
                if m is not listed[0]:
                    flags.append(f"Model {m[0]}: khác model trong yêu cầu – kiểm tra")
                    candidates["model"].append(m[0])
            models = listed
    printed_models = {_fold(m[1]) for m in models}
    for seg in segs:
        for raw in sorted(seg["unmarked_model"]):
            if _fold(_n(raw)) not in printed_models and raw not in candidates["model_unmarked"]:
                candidates["model_unmarked"].append(raw)

    year_out = []
    for cluster in _clusters(year_reads):
        value, rule = _decide(cluster, [], set())
        if value:
            year_out.append(value)
        else:
            seen = ", ".join(f"{v} ({len(d['photos'])} ảnh)" for v, d in cluster.items())
            flags.append(f"Năm sản xuất chưa chắc chắn: {seen}")
            candidates["year"] += list(cluster)

    fields = LabelFields(model=models[0][0] if models else "", ref="; ".join(dict.fromkeys(p["ref"] for p in pairs_out if p["ref"])),
                         lot=list(dict.fromkeys(v for p in pairs_out for v in p["lot"])),
                         sn=list(dict.fromkeys(v for p in pairs_out for v in p["sn"])),
                         year="; ".join(sorted(year_out)), flags=list(dict.fromkeys(flags)))
    if len(pairs_out) > 1:
        fields["pairs"] = pairs_out
    if candidates:
        fields["candidates"] = {k: list(dict.fromkeys(v)) for k, v in candidates.items()}
    return fields


def identifier_pairs(fields: dict) -> list[dict]:
    """Flat REF/LOT lists carry no positional links. Prefer the observed pairs."""
    pairs = fields.get("pairs") or []
    lots, sns = fields.get("lot") or [], fields.get("sn") or []
    if pairs:
        assigned = {s for p in pairs for s in p.get("sn") or []}
        loose = [s for s in sns if s not in assigned]
        return [*pairs, {"sn": loose}] if loose else pairs
    refs = [v.strip() for v in re.split(r"[;,]", fields.get("ref") or "") if v.strip()]
    if len(refs) <= 1 and len(lots) <= 1:
        return [{"ref": refs[0] if refs else "", "lot": lots, "sn": sns}]
    return [{"ref": v} for v in refs] + [{"lot": lots}, {"sn": sns}]


def identifier_lines(fields: dict) -> list[tuple[str, str]]:
    """Shared plain-text and certificate layout."""
    return code_lines(identifier_pairs(fields))


def label_lines(fields: dict, row: dict, main: bool = False) -> list[str]:
    """Print available label values, skipping model and REF values already shown on the row."""
    shown = [m for line in row.get("lines") or [] for m in CODE_LINE.finditer(line)]
    have_model = {_n(m.group(2)) for m in shown if not re.match(r"(?i)ref", m.group(1))}
    have_ref = {_n(v) for m in shown if re.match(r"(?i)ref", m.group(1)) for v in re.split(r"[;,]", m.group(2))}
    out = []
    if fields.get("model") and _n(fields["model"]) not in have_model:
        out.append(f"Model: {fields['model']}")
    for key, value in identifier_lines(fields):
        if key == "REF":
            value = "; ".join(v for v in value.split("; ") if _n(v) not in have_ref)
        if value:
            out.append(f"{key}: {value}")
    if fields.get("year"):
        out.append(f"Năm sản xuất: {fields['year']}")
    return out
