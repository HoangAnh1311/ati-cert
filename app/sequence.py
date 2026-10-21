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


def _label_words(ai: dict) -> set:
    return {w for w in _words(f"{ai.get('product') or ''} {ai.get('text') or ''}") if len(w) > 2 and not w.isdigit()}


def resolve(images: list[dict], item: dict) -> dict:
    """{"kinds": {image_id: {"kind", "src", "note"}}, "facts": {row_key: [label fields]}} for the group's finished photos.
    src: "tem" (the label's own evidence), "ai" (AI's pick, unchanged), "seq" (taken from the shooting order)."""
    rows = vision.labeled_rows(item)
    keys = {r["key"] for r in rows}
    names = {r["key"]: r["ten"] for r in rows}
    done = [i for i in order(images) if i.get("status") == "done" and i.get("ai")]
    steps = []
    for im in done:
        ai = im["ai"]
        if is_paper(ai):
            steps.append(("paper", im, ai.get("pointer") if ai.get("pointer") in keys else ""))
        elif ai.get("photo") in LABEL_PHOTOS and any(ai.get(f) for f in ("sn", "ref", "lot", "model", "product", "text")):
            steps.append(["label", im, _named(ai, rows), ""])
    labels = [s for s in steps if s[0] == "label"]
    # only labels whose text the AI transcribed vouch for their codes (an empty-text label's model may be the group's)
    anchors = [(s[1]["ai"], s[2]) for s in labels if s[2] and s[1]["ai"].get("text")]
    codes, common = _Codes(anchors, rows), _common_words(anchors)
    for s in labels:
        row, code = codes.lookup(s[1]["ai"])
        if not s[2] or codes.refines(s[2], row):
            s[2], s[3] = row, code
    known = defaultdict(list)
    for s in labels:
        if s[2] and s[1]["ai"].get("text"):
            known[s[2]].append(s[1]["ai"])
    nxt = {id(s[1]): labels[n + 1] if n + 1 < len(labels) else None for n, s in enumerate(labels)}
    out, seg = {}, _Segment()
    for step in steps:
        if step[0] == "paper":
            seg = _Segment(step[2], "pointer" if step[2] else "", known[step[2]], common)
            continue
        _, im, own, code = step
        ai = im["ai"]
        ahead = nxt[id(im)]
        ahead_kind = ahead and (ahead[2] or _ai_kind(ahead[1]["ai"], keys))
        cur_name = names.get(seg.key, seg.key)
        ai_kind = _ai_kind(ai, keys)
        has_sn = bool(ai.get("sn"))
        res = ("", "ai", "")
        if own:
            note = f"Theo mã {code} giống các tem của mục {names[own]}" if code else ""
            if ai_kind and ai_kind != own and has_sn and own != _model_row(ai, rows):
                res = (ai_kind, "ai", f"Kiểm tra: chữ trên tem giống mục {names[own]} hơn mục AI chọn")
            else:
                if ai_kind and ai_kind != own:
                    note = f"Kiểm tra: AI chọn mục {names[ai_kind]}, nhưng {'mã' if code else 'chữ'} trên tem giống mục {names[own]}"
                res = (own, "tem", note)
            if res[0] != seg.key:
                seg = _Segment(res[0], "tem", known[res[0]], common)
        elif ai_kind and ai_kind != seg.key and not has_sn and seg.key and seg.src != "stale" and \
                (fit := seg.fit(ai, rows, common)) != "conflict" and (fit == "match" or seg.src == "pointer"):
            # without an SN the AI pick is a guess: label evidence wins, a bare pointer only vetoes
            res = (seg.key, "seq", f"Kiểm tra: AI chọn mục {names[ai_kind]}, nhưng mã/chữ trên tem giống các tem của mục {cur_name}") \
                if fit == "match" else \
                ("", "ai", f"Chưa xếp: ảnh chụp ngay sau ảnh bút chỉ mục {cur_name}, nhưng AI xếp vào {names[ai_kind]}")
        elif ai_kind:
            res = (ai_kind, "ai", "")
            if ai_kind != seg.key:
                if seg.src == "pointer":
                    res = (ai_kind, "ai", f"Kiểm tra: ảnh chụp ngay sau ảnh bút chỉ mục {cur_name}, nhưng AI xếp vào {names[ai_kind]}")
                if ahead_kind == ai_kind:
                    seg = _Segment(ai_kind, "run")
                elif seg.key:
                    seg.src = "stale"
        elif seg.key and seg.src != "stale":
            fit = seg.fit(ai, rows, common)
            if fit == "conflict":
                other = _weak_other(_words(ai.get("product")), seg.key, rows)
                seg.src = "stale"
                res = ("", "ai", f"Chưa xếp: tem có vẻ thuộc mục khác{' (' + names[other] + ')' if other else ''} – có thể KSV đã chuyển mục mà không chụp lại giấy")
            elif fit == "match" or (seg.src == "pointer" and not (has_sn and seg.n)) or (not has_sn and ahead_kind == seg.key and seg.src != "run"):
                res = (seg.key, "seq", f"Xếp theo thứ tự chụp: ảnh nằm sau ảnh bút chỉ / các tem của mục {cur_name} – kiểm tra lại")
        if res[0] and res[0] == seg.key and res[1] != "ai":
            seg.add(ai, common)
        out[im["id"]] = {"kind": res[0], "src": res[1], "note": res[2]}
    return {"kinds": out, "facts": row_facts(done, out)}


def _common_words(labels: list[tuple[dict, str]]) -> set:
    """Words / codes the labels of two or more rows print (maker, address, CE number): no help telling rows apart."""
    rows_of = defaultdict(set)
    for ai, row in labels:
        for w in _label_words(ai) | _tokens(ai):
            rows_of[w].add(row)
    return {w for w, r in rows_of.items() if len(r) > 1}


def _weak_other(words: set, cur: str, rows: list[dict]) -> str:
    """A row other than the segment's that the label's product names at least half of (and the segment's row does not)."""
    if not words:
        return ""

    def cover(row):
        name = _words(row["ten"])
        return len(name & words) / len(name) if name else 0.0

    this = next((cover(r) for r in rows if r["key"] == cur), 0.0)
    best = max((r for r in rows if r["key"] != cur), key=cover, default=None)
    return best["key"] if best and cover(best) >= 0.5 and this < 0.25 else ""


def _finer(ai: dict, cur: str, rows: list[dict]) -> str:
    """A row whose name extends the segment's ("HDL-CHOLESTEROL" vs "CHOLESTEROL") and is printed whole on the label."""
    name = {r["key"]: _words(r["ten"]) for r in rows}
    if not name.get(cur):
        return ""
    words = _words(f"{ai.get('product') or ''} {ai.get('text') or ''}")
    return next((k for k, n in name.items() if n > name[cur] and n <= words), "")


FACT_FIELDS = ("model", "ref", "lot", "year", "maker", "country")


def _canon(values: list[str]) -> dict:
    """Misread variants of one code (OSR613402 next to OSR6134 ×3) map to the value most labels show; unrelated values
    (two real LOTs) stay apart."""
    counts = Counter(v for v in values if _code(v))
    kept = []
    for value, _ in sorted(counts.items(), key=lambda kv: (-kv[1], -len(kv[0]))):
        c = _code(value)
        if not any(_code(k) in c or c in _code(k) for k in kept):
            kept.append(value)
    return {v: next(k for k in kept if _code(k) in _code(v) or _code(v) in _code(k)) for v in counts}


def row_facts(done: list[dict], kinds: dict) -> dict:
    """Per row, what each SN-less label placed on it shows (any of model / REF / LOT / year / maker / country – labels
    carry any subset). Labels with a serial become chips and carry their own fields."""
    found = {}
    for im in done:
        ai, k = im["ai"], (kinds.get(im["id"]) or {}).get("kind")
        if not k or ai.get("sn"):
            continue
        fact = {f: (ai.get(f) or "").strip() for f in FACT_FIELDS}
        for f in ("ref", "lot"):
            if len(_code(fact[f])) < 3:
                fact[f] = ""
        if any(fact.values()):
            found.setdefault(k, []).append({**fact, "image": im["id"]})
    for facts in found.values():
        for f in ("ref", "lot"):
            canon = _canon([x[f] for x in facts])
            for x in facts:
                x[f] = canon.get(x[f], x[f])
    return found
