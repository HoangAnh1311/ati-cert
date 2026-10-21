"""Shooting-order context for one group's photos.

Inspectors shoot in order: a photo of the request sheet with the pen on a row, then several angles of that row's labels,
then the next row (usually in sheet order, sometimes not, sometimes without a new sheet photo). This module walks the
photos in capture order and decides, per label photo, which row it belongs to:
- the label's own evidence always wins and may start a new segment: the row's model printed on it, the row's name printed
  on it, or a code (REF / LOT / model / SN) it shares with labels that print their row's name;
- otherwise the AI's pick, or the row the pen last pointed at / a run of labels the AI put on the same row, fills in
  labels the AI could not place, as long as nothing on the label contradicts the segment (a code or words the segment's
  labels do not show, another row's name): then it stays unplaced, since the inspector may have moved on without
  re-shooting the sheet.
Labels carry any subset of fields, so no field is assumed present. It also collects, per row, the fields shown on its
SN-less labels."""
import re
from collections import Counter, defaultdict

from . import vision

LABEL_PHOTOS = {"tem", "khong_sn", "khong_model"}
CAMERA_NAME = re.compile(r"(?i)^(img|dsc|dscn|dscf|pxl|p|mvimg|photo|image)?[_-]?\d{3,}")
CODE_FIELDS = ("ref", "model", "lot", "sn", "dropped_sn")
YEAR = re.compile(r"(19|20)\d\d")


def _nat(name: str) -> list:
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name or "")]


def order(images: list[dict]) -> list[dict]:
    """Capture order: EXIF capture time when every photo has one, else the camera's file counter (IMG_6517 < IMG_6518),
    else upload order."""
    if images and all(i.get("taken_src") == "exif" and i.get("taken_at") for i in images):
        return sorted(images, key=lambda i: (i["taken_at"], _nat(i.get("filename"))))
    if images and all(CAMERA_NAME.match(i.get("filename") or "") or re.match(r"\d{8,}", i.get("filename") or "") for i in images):
        return sorted(images, key=lambda i: _nat(i.get("filename")))
    return sorted(images, key=lambda i: i.get("created_at") or 0)


_words = vision.name_words


def _code(text: str) -> str:
    return re.sub(r"[^0-9A-Z]", "", (text or "").upper())


def is_paper(ai: dict) -> bool:
    """A request-sheet photo the AI took for a label: sheet quantities ("0,25 box", "01 unit") or form fields ("Lot number:",
    "… main unit:"), and no serial unless the sheet shows several of them."""
    if ai.get("photo") == "giay_to":
        return True
    found = sum(1 for _ in vision.PAPER_QTY.finditer("\n".join([ai.get("product") or "", ai.get("text") or ""])))
    return found >= (2 if ai.get("sn") else 1)


def _codes(ai: dict) -> set:
    """The label's own codes, as the AI split them into fields (a field holding a name, often a row name the AI copied,
    is no code: only its tokens with a digit count)."""
    values = [ai.get(f) or "" for f in CODE_FIELDS] + list(ai.get("sn_list") or [])
    return {c for v in values for c in map(_code, v.split()) if len(c) >= 4 and re.search(r"\d", c) and not YEAR.fullmatch(c)}


UNIT = re.compile(r"\d+(V|VAC|VDC|HZ|A|MA|W|KW|VA|KVA|MM|CM|M|KG|G|ML|L|C|F|IN|PCS)")


def _tokens(ai: dict) -> set:
    """Everything code-like printed on the label (its fields and the tokens of its text, not ratings like 100-240V)."""
    text = {_code(t) for t in re.split(r"[\s/|,;:()\[\]]+", ai.get("text") or "")}
    return _codes(ai) | {c for c in text if len(c) >= 4 and re.search(r"\d", c) and not YEAR.fullmatch(c) and not UNIT.fullmatch(c)}


def _same(a: str, b: str) -> bool:
    """One code, allowing a misread / extended tail (OSR6134 vs OSR613402, MU9194 vs MU919400) on longer codes."""
    return a == b or min(len(a), len(b)) >= 5 and (a in b or b in a)


def _model_row(ai: dict, rows: list[dict]) -> str:
    """The one row whose model is printed on the label."""
    model, ref, printed = _code(ai.get("model")), _code(ai.get("ref")), _code(ai.get("text"))
    by_model = {r["key"] for r in rows if len(_code(r.get("model"))) >= 4
                and any(c and (_code(r["model"]) in c or (len(c) >= 4 and c in _code(r["model"]))) for c in (model, ref))
                and (not printed or any(c in printed for c in {_code(r["model"]), model, ref} if len(c) >= 4))}
    return by_model.pop() if len(by_model) == 1 else ""


def _named(ai: dict, rows: list[dict]) -> str:
    """The one row the label itself names (row model printed on it, or the row's name in its product)."""
    by_model = _model_row(ai, rows)
    if by_model:
        return by_model
    product = _words(ai.get("product")) | _words(ai.get("model"))
    if not product:
        return ""

    def score(row):
        name = _words(row["ten"])
        if not name:
            return 0.0, 0.0
        hit = len(name & product)
        return hit / len(name), 2 * hit / (len(name) + len(product))

    scored = sorted(((score(r), r["key"]) for r in rows), reverse=True)
    (cover, dice), key = scored[0]
    if cover < 0.75:
        return ""
    # the product line is the AI's own wording and often copies a row name from the prompt: the row's words must be printed
    printed = _words(ai.get("text"))
    if printed or ai.get("has_text"):
        name = _words(next(r["ten"] for r in rows if r["key"] == key))
        if len(name & printed) < 0.5 * len(name):
            return ""
    rivals = [s for s, _ in scored[1:] if s[0] >= 0.75]
    return key if not rivals or dice - rivals[0][1] >= 0.15 else ""


def _ai_kind(ai: dict, keys: set) -> str:
    kind = ai.get("kind_ai") or ai.get("kind")
    return kind if kind in keys else ""


class _Codes:
    """Codes of the labels that name their row, mapped to that row. A code seen on labels naming two rows belongs to
    the more specific one when its name contains the other's ("HDL-CHOLESTEROL" read off a cut "HDL-CHOLESTEROL
    CALIBRATOR" label), else to neither; codes all rows' labels print (a maker's address, a CE number) count for none."""

    def __init__(self, labels: list[tuple[dict, str]], rows: list[dict]):
        self.words = {r["key"]: _words(r["ten"]) for r in rows}
        owned, seen = defaultdict(set), defaultdict(set)
        for ai, row in labels:
            for c in _codes(ai):
                owned[c].add(row)
            for t in _tokens(ai):
                seen[t].add(row)
        self.row = {}
        for c, keys in owned.items():
            top = self._specific(keys | seen[c])
            if top:
                self.row[c] = top

    def _specific(self, keys: set) -> str:
        for k in keys:
            if all(o == k or self.words[o] and self.words[o] <= self.words[k] for o in keys):
                return k
        return ""

    def lookup(self, ai: dict) -> tuple[str, str]:
        """(row, code) when the codes printed on the label point at one row (exact codes before misread variants)."""
        tokens = _tokens(ai)
        for same in (str.__eq__, _same):
            hits = {}
            for t in tokens:
                for c, row in self.row.items():
                    if same(t, c):
                        hits.setdefault(row, c)
            if hits:
                top = self._specific(set(hits))
                return (top, hits[top]) if top else ("", "")
        return "", ""

    def refines(self, named: str, row: str) -> bool:
        """A label naming `named` whose codes are `row`'s: `row` when its name contains everything the label names."""
        return bool(row and row != named and self.words.get(named) and self.words[named] <= self.words[row])


class _Segment:
    """What the labels placed on the current row so far show."""

    def __init__(self, key: str = "", src: str = "", known: list = (), common: set = frozenset()):
        """`known`: the labels anywhere in the group that name this row."""
        self.key, self.src, self.codes, self.words, self.n = key, src, set(), set(), 0
        for ai in known:
            self.add(ai, common, placed=False)

    def add(self, ai: dict, common: set, placed: bool = True):
        self.codes |= _tokens(ai) - common
        self.words |= _label_words(ai) - common
        self.n += placed

    def fit(self, ai: dict, rows: list[dict], common: set) -> str:
        """"match": the label shows a code of the segment's labels; "conflict": it shows another row's name, a REF /
        model unlike the segment's, or words none of the segment's labels have; "" nothing to compare."""
        tokens = _tokens(ai)
        if any(_same(t, c) for t in tokens for c in self.codes):
            return "match"
        if _weak_other(_words(ai.get("product")), self.key, rows) or _finer(ai, self.key, rows):
            return "conflict"
        own = {_code(ai.get(f)) for f in ("ref", "model")} - {""}
        if own and self.codes and not any(_same(c, t) for c in own for t in self.codes):
            return "conflict"
        words = _label_words(ai) - common
        shared = words & self.words
        if len(shared) >= 2 and len(shared) >= 0.3 * len(words):
            return "match"
        if len(words) >= 3 and len(self.words) >= 3:
            return "conflict"
        return ""


