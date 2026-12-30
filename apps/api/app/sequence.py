"""Shooting-order segmentation: which machine (app.pool) and which row of it (resolve) each photo belongs to.

The inspector's routine: photos are shot in order (EXIF time). Before an item's photos the inspector photographs the
request sheet with a pen / finger / ruler on that item's row (a marker); from then on photos belong to that item until
the next marker. Small items may have no marker; an item may be shot several times (carton, product, labels); overview
photos carry no label data but belong to the current item. One model, `segment`, applies it to any targets (machines or
rows), given what each photo shows:
(a) the timeline is cut into segments at markers (and at folder changes and long pauses);
(b) a segment's target is the pointed one unless printed evidence (a code / model / name of another target on its labels)
    contradicts it; a pointer read off a copied line only, or one that repeats an earlier segment's row while the labels
    show other codes, is weak;
(c) inside a segment, labels that keep naming another target are an item shot without a marker: their content decides;
    a stretch without a marker takes the target its labels name, else its neighbour's by time (a long pause breaks it);
(d) a lone label naming another target inside a run of one target is a suspected misread: flagged, not followed;
(e) every decision carries a short Vietnamese reason and a confidence; below TUNE["assign"] the photo waits in the tray
    with ranked suggestions, never silently placed.
The AI's own pick for a photo is the weakest evidence: it orders suggestions and confirms a pointer, never beats one."""
import re
import unicodedata
from collections import Counter, defaultdict
from typing import Optional

from . import vision

LABEL_PHOTOS = {"tem", "khong_sn", "khong_model"}
CAMERA_NAME = re.compile(r"(?i)^(img|dsc|dscn|dscf|pxl|p|mvimg|photo|image)?[_-]?\d{3,}")
UNIT_DIR = re.compile(r"(?i)^\s*(máy|may|unit|thiết bị|thiet bi|tb|bộ|bo)\s*0*\d+\s*$")
CODE_FIELDS = ("ref", "model", "lot", "sn", "dropped_sn")
YEAR = re.compile(r"(19|20)\d\d")
USER, PRINTED, WORDS, AI = 4, 3, 2, 1
TUNE = {
    "gap_s": 600,  # a pause this long (EXIF seconds) ends a segment: the inspector may have moved on
    "run": 2,  # labels in a row naming another target that make a change of item (fewer: a lone label)
    "island": 2,  # labels of the surrounding target on each side that make a lone contradicting label a suspected misread
    "fill": 12,  # most labels with codes of their own a sandwich without a marker may fill
    "common": 3,  # a code printed in the segments of this many items is a maker's / CE / address number, not an item's
    "repeat": 3,  # a pointer read in this many separate visits is a copied line, not where the pen is
    "assign": 0.6,  # below this confidence a photo waits in the tray with ranked suggestions
}
SHIPPING = re.compile(r"(?i)\b(?:h?awb\b|air\s*way\s*bill|waybill|no\.?\s*of\s*pieces|total\s*(?:no\.?\s*of\s*)?pieces|"
                      r"kiện hàng\s*:?\s*\d+\s*/\s*\d+)")
FORM = re.compile(r"(?i)model\s*/\s*ký mã hiệu\s*:|hãng,?\s*nước chủ sở hữu|hãng sản xuất\s*/\s*cơ sở sản xuất|"
                  r"năm sản xuất\s*:?\s*(?:từ\s*)?năm\s*\d{4}\s*trở về sau|\(\s*mua trực tiếp từ hãng|cam kết (?:cung cấp|đáp ứng)")
SHEET_QTY = r"\s*[:：]?\s*\d{1,3}(?:[.,]\d{1,3})?\s*(?:hop|cai|bo|chiec|lo|chai|cuon|tui|thung|tuyp|kit|binh|can)\b"  # on folded text


def _nat(name: str) -> list:
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name or "")]


def folder_of(path: str) -> str:
    parts = [p for p in re.split(r"[\\/]+", path or "") if p][:-1]
    return "/".join(p for p in parts if not UNIT_DIR.match(p))


def _folder(image: dict) -> str:
    return image.get("folder") or folder_of(image.get("pool_path") or (image.get("pool") or {}).get("path"))


def ordered_with_source(images: list[dict]) -> tuple[str, list[dict]]:
    """Both pool and row passes use complete EXIF, then camera counters within one folder, then drop or upload order."""
    if images and all(i.get("taken_src") == "exif" and i.get("taken_at") for i in images):
        return "exif", sorted(images, key=lambda i: (i["taken_at"], _nat(i.get("filename"))))
    if images and all(CAMERA_NAME.match(i.get("filename") or "") for i in images) and len({_folder(i) for i in images}) == 1:
        return "filename", sorted(images, key=lambda i: _nat(i.get("filename")))
    if images and all(i.get("pool_seq") is not None or (i.get("pool") or {}).get("seq") is not None for i in images):
        return "drop", sorted(images, key=lambda i: (i.get("pool_seq") or (i.get("pool") or {}).get("seq") or 0, i.get("created_at") or 0))
    return "upload", sorted(images, key=lambda i: i.get("created_at") or 0)


def order(images: list[dict]) -> list[dict]:
    return ordered_with_source(images)[1]


def taken(image: dict) -> Optional[float]:
    return image.get("taken_at") if image.get("taken_src") == "exif" and image.get("taken_at") else None


_words = vision.name_words


def _code(text: str) -> str:
    return re.sub(r"[^0-9A-Z]", "", (text or "").upper())


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", (text or "").lower())
    return re.sub(r"\s+", " ", "".join(c for c in text if not unicodedata.combining(c)).replace("đ", "d")).strip()


def is_paper(ai: dict) -> bool:
    """A request-sheet photo the AI took for a label: sheet quantities ("0,25 box", "01 unit") or form fields ("Lot number:",
    "… main unit:"), and no serial unless the sheet shows several of them."""
    if ai.get("photo") == "giay_to":
        return True
    return vision.looks_like_sheet(ai)


def is_shipping(ai: dict) -> bool:
    """An air waybill / carton shipping label: never a device label."""
    return ai.get("photo") == "van_chuyen" or bool(SHIPPING.search(ai.get("text") or ""))


def _row_name(ten: str) -> str:
    return _fold(re.sub(r"\s*[:：]\s*\d.*$", "", re.sub(r"\s*\([^)]*\)\s*$", "", ten or "")))


def sheet_row(ai: dict, rows: list[dict]) -> tuple[bool, str]:
    """(is a request sheet, the row its copied text names) for a photo the AI did not take for one: the request form's
    machine header ("Model/Product code:", "Owner and country") names the main row, a line "<row name>: 01 unit" names
    that row. The copied line is often the ticked row next to the pointed one, so it is only a weak pointer."""
    text = "\n".join(x for x in (ai.get("text") or "", ai.get("product") or "") if x)
    lines = [_fold(x).lstrip("-+•* ") for x in (ai.get("text") or "").splitlines()]
    named = set()
    for r in rows:
        name = _row_name(r["ten"])
        if r["key"] != "main" and len(name) >= 4 and any(re.match(re.escape(name) + "(?:" + SHEET_QTY + r"|\s*[:：]\s*$)", ln, re.I) for ln in lines):
            named.add(r["key"])
    if len(named) == 1:
        return True, named.pop()
    if FORM.search(text):
        mains = [r["key"] for r in rows if r["key"] == "main" or r["key"].endswith("/main")]
        hit = [k for k in mains if any(len(c) >= 4 and c in _code(text) for c in (_code(next(r for r in rows if r["key"] == k).get("model")),))]
        return True, (hit[0] if len(hit) == 1 else mains[0] if len(mains) == 1 else "")
    return bool(named), ""


def _codes(ai: dict) -> set:
    """The label's own codes, as the AI split them into fields (a field holding a name, often a row name the AI copied,
    is no code: only its tokens with a digit count)."""
    values = [ai.get(f) or "" for f in CODE_FIELDS] + list(ai.get("sn_list") or [])
    return {c for v in values for c in map(_code, v.split()) if len(c) >= 4 and re.search(r"\d", c) and not YEAR.fullmatch(c)}


DATE = re.compile(r"20\d\d(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])")
UNIT = re.compile(r"\d+(V|VAC|VDC|HZ|A|MA|W|KW|VA|KVA|MM|CM|M|KG|G|ML|L|C|F|IN|PCS)")


def _tokens(ai: dict) -> set:
    """Everything code-like printed on the label (its fields and the tokens of its text, not ratings like 100-240V)."""
    text = {_code(t) for t in re.split(r"[\s/|,;:()\[\]]+", ai.get("text") or "")}
    return _codes(ai) | {c for c in text if len(c) >= 4 and re.search(r"\d", c) and not YEAR.fullmatch(c) and not UNIT.fullmatch(c)}


def _same(a: str, b: str) -> bool:
    """One code, allowing a misread / extended tail (OSR6134 vs OSR613402, MU9194 vs MU919400) on longer codes."""
    return a == b or min(len(a), len(b)) >= 5 and (a in b or b in a)


def _identifier_rows(ai: dict, identifiers: dict) -> dict:
    """Exact request identifiers, allowing model and REF to swap fields. A second code can narrow a shared one."""
    model, printed = _code(ai.get("model")), _code(ai.get("text"))
    # A model can be copied from the prompt. Require its own transcript support when text is available.
    models = identifiers.get(model, {}) if not printed or model in printed else {}
    refs = identifiers.get(_code(ai.get("ref")), {})
    both = {k: why for k, why in models.items() if k in refs}
    return both or {**models, **refs}


def _named(ai: dict, rows: list[dict], guess: bool = False) -> str:
    """The one row the product names. guess: accept the name whether or not those words are printed."""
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
    # a photo read with no printed words has nothing behind `product`: that is the model's guess, not print
    if not guess and ("text" in ai or ai.get("has_text")):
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

    def __init__(self, labels: list[tuple[dict, str]], rows: list[dict], noise: set = frozenset()):
        self.words, self.noise = {r["key"]: _words(r["ten"]) for r in rows}, noise
        owned, seen = defaultdict(set), defaultdict(set)
        for ai, row in labels:
            for c in _codes(ai) - noise:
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
        tokens = _tokens(ai) - self.noise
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


def _finer(ai: dict, cur: str, rows: list[dict]) -> str:
    """A row whose name extends `cur`'s ("HDL-CHOLESTEROL" vs "CHOLESTEROL") and is printed whole on the label."""
    name = {r["key"]: _words(r["ten"]) for r in rows}
    if not name.get(cur):
        return ""
    words = _words(f"{ai.get('product') or ''} {ai.get('text') or ''}")
    return next((k for k, n in name.items() if n > name[cur] and n <= words), "")


# ---------- the segmentation model ----------

class Step:
    """What one photo brings to the timeline."""

    def __init__(self, sid: str, t: Optional[float] = None, folder: str = ""):
        self.id, self.t, self.folder = sid, t, folder
        self.marker = False  # a request-sheet photo: starts a segment
        self.ptr, self.weak = "", False  # the target the pen points at; weak: only read off the sheet's copied line
        self.again = 0  # visits the same pointer was read in (a copied line)
        self.line = ""  # the pointed line, when finer than the target (a row of a machine); visits are told apart by it
        self.own, self.level, self.why = "", 0, ""  # the photo's own evidence (USER / PRINTED / WORDS / AI) and its wording
        self.codes, self.words = set(), set()  # what it prints, to compare with a target's labels
        self.serial = False  # prints a serial: one unit, not filled in by shooting order alone
        self.ref = ""  # the product's REF: the same for every unit of one row
        self.matches = {}  # request rows matching the label's model / REF, with reasons
        self.fit = None  # fit(target, codes, words) -> "match" / "conflict" / "": the label against a target's labels
        self.ai = ""  # the AI's pick, kept for suggestions even when stronger evidence decides


def placement(target="", conf=0.0, src="", why="", sugg=(), seg=0, flag=False) -> dict:
    return {"target": target, "conf": round(conf, 2), "src": src, "why": why, "sugg": list(sugg), "seg": seg, "flag": flag}


def _rank(cands) -> list:
    best = {}
    for target, score, why in cands:
        if target and (target not in best or score > best[target][0]):
            best[target] = (score, why)
    return [(t, why) for t, (_, why) in sorted(best.items(), key=lambda kv: -kv[1][0])][:3]


def _overlap(a: set, b: set) -> bool:
    return any(_same(x, y) for x in a for y in b)


class _Run:
    """Consecutive steps whose own evidence names one target."""

    def __init__(self, step: Step):
        self.target, self.steps = step.own, [step]

    @property
    def level(self) -> int:
        return max(s.level for s in self.steps)

    @property
    def why(self) -> str:
        return max(self.steps, key=lambda s: s.level).why

    def count(self) -> int:
        return sum(s.level > 0 for s in self.steps)

    def score(self) -> float:
        """Printed code / model 3 (beats a clearly read pointer, 2), name words 1.5 (+1 when the AI picked it too), AI
        picks alone 1.5 – 2: never more than the pointer."""
        if self.level >= PRINTED:
            return 3.0
        if self.level == WORDS:
            return 1.5 + any(s.ai == self.target for s in self.steps)
        return min(1.5 + 0.25 * (self.count() - 1), 2.0)


def segment(steps: list[Step], label, order=(), twins=None) -> dict:
    """{step id: placement} for steps in capture order. label(target) names a target in Vietnamese ("Pedal item …",
    "equipment 02"); order lists the targets as the sheet does (the next one is a suggestion for an unplaced segment)."""
    hard = _hard(steps)
    common = common_codes(steps)
    _repeated(hard)
    known = defaultdict(lambda: (set(), set()))
    for s in steps:
        s.codes = s.codes - common
        if s.own and s.level >= WORDS:
            known[s.own][0].update(s.codes)
            known[s.own][1].update(s.words)
    out, history = {}, []
    for n, seg in enumerate(hard):
        _Segment(seg, n, label, order, history, known, out, twins or {}).place()
    _neighbours(hard, label, out)
    _lone_segments(hard, label, out)
    return out


def _lone_segments(hard, label, out):
    """A segment only its pointer gives to P, between segments of one other target T whose evidence its labels show
    (words, the AI's pick): the pen was likely misread – tray, T suggested first."""
    def main(seg):
        got = Counter(out[s.id]["target"] for s in seg if out.get(s.id, {}).get("target"))
        return got.most_common(1)[0][0] if got else ""

    mains = [main(seg) for seg in hard]
    for n, seg in enumerate(hard):
        P = mains[n]
        if not (seg[0].marker and P and 0 < n < len(hard) - 1) or mains[n - 1] != mains[n + 1] or mains[n - 1] in ("", P):
            continue
        T = mains[n - 1]
        if any(s.own == P and s.level >= WORDS for s in seg) or not any(s.own == T or s.ai == T for s in seg):
            continue
        why = f"chụp giữa các loạt ảnh của {label(T)}, chỉ có bút chỉ {label(P)} và tem lại giống {label(T)} – có thể đọc nhầm dòng bút chỉ"
        for s in seg:
            if out.get(s.id, {}).get("target") == P and s.level < USER:
                out[s.id] = placement("", 0.4, "", why, [(T, f"chụp giữa các loạt ảnh của {label(T)}"), (P, f"bút chỉ vào {label(P)}")], n, True)


def common_codes(steps: list[Step]) -> set:
    """Codes printed in the segments of `common` different items (a maker's CE / address number, the machine's model on
    each of its accessories): they tell no item from another. A segment is told apart by its pointer, else its place."""
    items = defaultdict(set)
    for n, seg in enumerate(_hard(steps)):
        who = _line(seg[0]) if seg[0].marker and _line(seg[0]) else f"#{n}"
        for s in seg:
            for c in s.codes:
                items[c].add(who)
    return {c for c, who in items.items() if len(who) >= TUNE["common"]}


def _repeated(hard: list[list[Step]]):
    """Each item is pointed at once (a sheet re-shot right away is the same visit): a pointer read in `repeat` separate
    visits is the AI copying one line of the sheet, so it is only weak wherever it is read."""
    visits, prev = Counter(), None
    for seg in hard:
        m = seg[0] if seg[0].marker and seg[0].ptr and not seg[0].weak else None
        if m and _line(m) != prev:
            visits[_line(m)] += 1
        prev = _line(m) if m else prev
    for seg in hard:
        if seg[0].marker and seg[0].ptr and not seg[0].line and visits[seg[0].ptr] >= TUNE["repeat"]:
            seg[0].weak, seg[0].again = True, visits[_line(seg[0])]


def _line(step: Step) -> str:
    return step.line or step.ptr


def _hard(steps: list[Step]) -> list[list[Step]]:
    """Segments: a marker, a folder change or a long pause starts one."""
    segs = []
    for s in steps:
        prev = segs[-1][-1] if segs else None
        pause = prev and s.t is not None and prev.t is not None and s.t - prev.t >= TUNE["gap_s"]
        if not segs or s.marker or s.folder != prev.folder or pause:
            segs.append([])
        segs[-1].append(s)
    return segs


def _undated(codes: set) -> set:
    """Without production / expiry dates: two items of one delivery share them."""
    return {c for c in codes if not DATE.fullmatch(c)}


class _Segment:
    """One marker (or none) and the photos up to the next: its parts are the runs of labels naming one target."""

    def __init__(self, steps, n, label, order, history, known, out, twins):
        self.steps, self.n, self.L, self.order, self.history, self.known, self.out = steps, n, label, order, history, known, out
        self.twins = twins
        self.marker = steps[0] if steps[0].marker else None

    def put(self, step, target, conf, src, why, sugg=()):
        if conf < TUNE["assign"] or not target:
            cands = list(sugg) or ([(target, why)] if target else [])
            self.out[step.id] = placement("", conf, "", why, cands, self.n, True)
        else:
            self.out[step.id] = placement(target, conf, src, why, sugg if conf < 0.75 else (), self.n, conf < 0.75)

    def place(self):
        runs = self._runs()
        lone = self._lone(runs)
        parts = []
        for r in runs:
            if r in lone:
                continue
            if parts and parts[-1].target == r.target:
                parts[-1].steps += r.steps
            else:
                parts.append(r)
        decisions = []
        for k, part in enumerate(parts):
            decisions.append(self._head(part) if k == 0 and self.marker else self._unmarked(part, decisions[-1] if decisions else None))
        if self.marker and not parts:
            decisions.append(self._head(None))
        pos = {id(s): i for i, s in enumerate(self.steps)}
        part_of = {id(s): k for k, part in enumerate(parts) for s in part.steps}
        lone_ids = {id(s) for r in lone for s in r.steps}
        span = [(pos[id(p.steps[0])], pos[id(p.steps[-1])]) for p in parts]
        stale = set()
        for i, s in enumerate(self.steps):
            if s.level >= USER:
                self.out[s.id] = placement(s.own, 1.0, "user", "bạn đã chọn", seg=self.n)
            elif len(s.matches) > 1:
                self.put(s, "", 0.4, "", "model / REF khớp nhiều mục – cần xác nhận", s.matches.items())
            elif id(s) in lone_ids:
                self._lone_put(s, i)
            elif id(s) in part_of:
                k = part_of[id(s)]
                target, conf, src, why, sugg = decisions[k]
                if target and s.own != target:
                    why, conf = f"{why}; Kiểm tra: AI đọc tem này giống {self.L(s.own)}", min(conf, 0.7)
                self.put(s, target, conf, src, why, sugg)
            else:
                k = max((j for j, (a, _) in enumerate(span) if a < i), default=-1)
                if k < 0 and self.marker and decisions:
                    k = 0
                if k < 0:
                    self._edge(s, decisions[0] if decisions else None, parts[0] if parts else None, before=True)
                elif span and k < len(span) and span[k][1] > i:
                    self._follow(s, k, parts, decisions, stale, inside=True)
                elif k + 1 < len(parts):
                    self._between(s, decisions[k], decisions[k + 1])
                elif self.marker and k == 0:
                    self._follow(s, k, parts, decisions, stale, inside=False)
                else:
                    self._edge(s, decisions[k], parts[k], before=False, stale=k in stale)
                    if s.fit and self.out[s.id]["target"] == "" and decisions[k][0]:
                        stale.add(k)
        ptr = _line(self.marker) if self.marker else ""
        for k, (d, part) in enumerate(zip(decisions, parts)):
            if d[0] and d[1] >= TUNE["assign"]:
                self.history.append((d[0], set().union(*(s.codes for s in part.steps)), self.n, ptr if k == 0 else "",
                                     {s.ref for s in part.steps if s.ref}))
        if self.marker and not parts and decisions and decisions[0][0] and decisions[0][1] >= TUNE["assign"]:
            self.history.append((decisions[0][0], set(), self.n, ptr, set()))

    def _runs(self):
        runs = []
        for s in self.steps:
            if s.own:
                if runs and runs[-1].target == s.own:
                    runs[-1].steps.append(s)
                else:
                    runs.append(_Run(s))
        return runs

    def _lone(self, runs):
        """Short runs with `island` labels of one other target on each side: suspected misreads."""
        k, lone = TUNE["island"], []
        for i, r in enumerate(runs):
            if len(r.steps) >= TUNE["run"] or r.level >= USER:
                continue
            before = [s.own for x in reversed(runs[:i]) for s in reversed(x.steps)][:k]
            after = [s.own for x in runs[i + 1:] for s in x.steps][:k]
            if len(before) == k == len(after) and len(set(before + after)) == 1 and before[0] != r.target:
                lone.append(r)
        return lone

    def _evidence(self, part, target):
        """Codes of the target's labels anywhere; words only of this visit's (a label's languages / layout vary by item)."""
        return self.known[target][0] | set().union(*(s.codes for s in part.steps)), set().union(*(s.words for s in part.steps))

    def _stale(self, line, codes):
        """The pen is on the line of an earlier segment, but this segment's labels show other codes."""
        codes = _undated(codes)
        return any(h[3] == line and _undated(h[1]) and codes and not _overlap(_undated(h[1]), codes) for h in self.history)

    def _twin(self, target, codes, refs):
        """A row named almost like `target` that has no labels yet, or whose labels show this REF or these codes."""
        for k in self.twins.get(target, ()):
            seen = _undated(set().union(set(), *(h[1] for h in self.history if h[0] == k)))
            same_ref = refs & set().union(set(), *(h[4] for h in self.history if h[0] == k))
            if not seen or same_ref or _overlap(seen, _undated(codes)):
                return k
        return ""

    def _revisit(self, target):
        return any(h[0] == target and h[2] < self.n - 1 for h in self.history)

    def _next(self):
        prev = next((h[0] for h in reversed(self.history)), "")
        if prev in self.order and self.order.index(prev) + 1 < len(self.order):
            nxt = self.order[self.order.index(prev) + 1]
            return [(nxt, 0.5, f"mục kế tiếp trên giấy sau {self.L(prev)}")]
        return []

    def _head(self, run):
        """(target, conf, src, why, sugg) of a marked segment: the pointer weighed against what its first labels show."""
        m, L = self.marker, self.L
        P, weak = m.ptr, m.weak
        last = self.history[-1] if self.history else None
        if P and last and last[2] == self.n - 1 and last[3] == _line(m) and last[0] != P:
            # the sheet re-shot on the same line, whose labels last time printed another target: that one goes on
            P, weak = last[0], False
            said = f"ảnh giấy chụp lại cùng dòng như loạt trước, các tem loạt trước in {L(P)}"
            stale = False
        else:
            codes = set().union(*(s.codes for s in self.steps))
            stale = P and not weak and not m.line and self._stale(P, codes)
            said = ""
        refs = {s.ref for s in self.steps if s.ref}
        twin = self._twin(P, codes, refs) if stale and run else ""
        if twin:
            why = f"Kiểm tra: bút chỉ đọc là {L(P)} nhưng mã trên tem khác loạt trước của mục đó – xếp vào dòng gần giống {L(twin)}"
            return twin, 0.6, "seq", why, _rank([(twin, 2, why), (P, 1, f"bút chỉ vào {L(P)}")])
        weak = weak or stale
        said = said or (f"bút chỉ {L(P)} như một loạt trước nhưng mã trên tem khác – có thể đọc nhầm dòng bút chỉ" if stale else
                f"đọc được bút chỉ {L(P)} ở {m.again} lần chụp giấy khác nhau – có thể AI chép nhầm dòng" if m.again else
                f"ảnh giấy yêu cầu chép dòng {L(P)} (chưa rõ bút chỉ dòng nào)" if weak else f"ảnh giấy yêu cầu, bút chỉ vào {L(P)}") if P else ""
        sP = (1.0 if weak else 2.0) if P else 0.0
        if not run:
            if P and not weak:
                return P, 0.7, "sheet", said, ()
            if P:
                return P, 0.45, "sheet", said, _rank([(P, 1, said)] + self._next())
            return "", 0.4, "", "ảnh giấy yêu cầu nhưng không đọc được bút chỉ vào dòng nào", _rank(self._next())
        T, level, n = run.target, run.level, run.count()
        content = f"tem in {run.why}" if level >= WORDS else f"AI đọc {n} tem giống {L(T)}"
        if P == T:
            conf = {PRINTED: 0.95, WORDS: 0.9}.get(level, 0.75 if weak else 0.9)
            return T, conf, "tem" if level >= PRINTED else "sheet", f"{said}; {content}", ()
        sT = run.score() - (1 if P and self._revisit(T) else 0)
        revisit = f"; {L(T)} đã chụp ở loạt trước" if P and self._revisit(T) else ""
        sugg = _rank([(T, sT, content), (P, sP, said)] + ([] if level >= WORDS else self._next()))
        margin = sT - sP
        if margin >= 1:
            conf = min({PRINTED: 0.8, WORDS: 0.7}.get(level, 0.6 if n >= TUNE["run"] else 0.55), 0.55 + 0.1 * margin)
            why = f"Kiểm tra: {content}, khác {said}" if P else content
            return T, conf, "tem" if level >= PRINTED else "words" if level == WORDS else "ai", why, sugg
        if P and not weak:  # only a printed code overrules the pen
            return P, 0.6, "sheet", f"Kiểm tra: {said}, tem có {content.removeprefix('tem in ')} của {L(T)}", sugg
        if P:
            return P, 0.45, "sheet", f"{said}, nhưng {content}{revisit}", sugg
        return T, 0.45, "ai", content, sugg

    def _unmarked(self, run, before):
        """(target, conf, src, why, sugg) of labels without a marker: what they print decides; the AI's pick only suggests."""
        L, T, level, n = self.L, run.target, run.level, run.count()
        moved = f" – không có ảnh giấy chỉ mục mới (trước đó: {L(before[0])})" if before and before[0] else ""
        if level >= PRINTED:
            if self._revisit(T) and before and before[0]:
                return T, 0.5, "tem", f"tem in {run.why}{moved}; {L(T)} đã chụp ở loạt trước", \
                    _rank([(T, 2, f"tem in {run.why}"), (before[0], 1, "loạt ảnh đang chụp")])
            return T, 0.8 if not before else 0.75, "tem", f"tem in {run.why}{moved}", ()
        if level == WORDS:
            if before and before[0] and n < TUNE["run"]:
                return T, 0.45, "words", f"tem in {run.why}{moved}", \
                    _rank([(before[0], 1.5, f"chụp sau các ảnh của {L(before[0])}"), (T, 1, f"tem in {run.why}")])
            return T, 0.65, "words", f"tem in {run.why}{moved}", ()
        sugg = [(T, run.score(), f"AI đọc {n} tem giống {L(T)}")]
        if before and before[0]:
            if n < TUNE["run"] and before[1] >= TUNE["assign"]:
                return before[0], min(before[1], 0.6), "seq", f"{before[3]}; Kiểm tra: AI đọc tem giống {L(T)}", ()
            sugg.append((before[0], 1, f"loạt ảnh trước thuộc {L(before[0])}"))
        if n >= TUNE["run"]:
            return T, 0.6, "ai", f"{'Kiểm tra: ' if moved else ''}AI đọc {n} tem giống {L(T)}{moved}", _rank(sugg + self._next())
        return T, 0.45, "ai", f"AI đọc {n} tem giống {L(T)}{moved}", _rank(sugg + self._next())

    def _fits(self, s, part, target):
        """Against the row the segment was given to and the row its own labels named (the pen may have overruled them):
        a conflict only when the label fits neither."""
        if not s.fit:
            return ""
        got = [s.fit(t, *self._evidence(part, t)) for t in dict.fromkeys((target, part.target))]
        return "match" if "match" in got else "" if "" in got else "conflict"

    def _follow(self, s, k, parts, decisions, stale, inside):
        """A photo without evidence of its own inside / after a part: that part's, unless the label contradicts it."""
        target, conf, src, why, sugg = decisions[k]
        L = self.L
        if not target:
            self.put(s, "", conf, "", why, sugg)
            return
        if src == "ai":
            self.put(s, "", 0.4, "", f"chụp cùng loạt với các tem AI đọc giống {L(target)} (chưa có bằng chứng in trên tem)",
                     [(target, f"chụp cùng loạt với các tem AI đọc giống {L(target)}")])
            return
        fit = self._fits(s, parts[k], target) if parts else ""
        if fit == "foreign" and (k > 0 or not self.marker):
            self.put(s, "", 0.4, "", f"tem có mã chưa thấy ở các ảnh của {L(target)}, không có ảnh giấy chỉ mục",
                     [(target, f"chụp giữa các ảnh của {L(target)}")])
            return
        if fit == "conflict" or (not inside and k in stale):
            if not inside:
                stale.add(k)
            reason = "tem khác các tem" if fit == "conflict" else "chụp sau một tem khác các tem"
            self.put(s, "", 0.4, "", f"{reason} của {L(target)} – có thể đã chuyển món mà không chụp lại giấy",
                     [(target, f"chụp sau ảnh giấy / các tem của {L(target)}")])
            return
        if k > 0 or not self.marker:
            src, why, conf = "seq", f"chụp giữa các ảnh của {L(target)}", min(conf, 0.65 if fit == "match" else 0.6)
            if s.serial and fit != "match":
                self.put(s, "", 0.4, "", f"tem có số serial riêng, chụp giữa các ảnh của {L(target)}",
                         [(target, f"chụp giữa các ảnh của {L(target)}")])
                return
        self.put(s, target, conf, src, why, sugg)

    def _lone_put(self, s, i):
        around = next(o.own for o in reversed(self.steps[:i]) if o.own and o.own != s.own)
        L = self.L
        if s.level == AI:
            near = next(o for o in reversed(self.steps[:i]) if o.own == around)
            d = self.out.get(near.id, {}).get("target") or around
            self.put(s, d, 0.6, "seq", f"chụp giữa loạt ảnh của {L(d)}; Kiểm tra: AI đọc tem giống {L(s.own)}")
            return
        self.put(s, "", 0.4, "", f"Nghi đọc nhầm: tem lẻ in {s.why} của {L(s.own)} giữa loạt ảnh của {L(around)}",
                 [(around, f"chụp giữa loạt ảnh của {L(around)}"), (s.own, f"tem in {s.why}")])

    def _between(self, s, a, b):
        L = self.L
        if a[0] and b[0]:
            self.put(s, "", 0.4, "", f"chụp giữa {L(a[0])} và {L(b[0])}, không có ảnh giấy chỉ mục",
                     [(a[0], f"chụp sau các ảnh của {L(a[0])}"), (b[0], f"chụp trước các tem của {L(b[0])}")])
        else:
            self.put(s, "", 0.4, "", "chưa rõ thuộc mục nào", [(x[0], x[3]) for x in (a, b) if x[0]])

    def _edge(self, s, d, part, before, stale=False):
        """A photo before the first / after the last label of a stretch without a marker: that item's, if shot close by
        and not unlike its labels."""
        if not d or not d[0] or part is None:
            self.out[s.id] = placement("", 0.0, "", "", (), self.n)
            return
        L, target = self.L, d[0]
        anchor = part.steps[0] if before else part.steps[-1]
        where = "ngay trước" if before else "ngay sau"
        near = s.t is not None and anchor.t is not None and abs(s.t - anchor.t) < TUNE["gap_s"]
        fit = self._fits(s, part, target)
        if near and d[1] >= TUNE["assign"] and d[2] != "ai" and fit not in ("conflict", "foreign") and not stale and not (s.serial and fit != "match"):
            self.put(s, target, 0.6, "seq", f"chụp {where} các tem của {L(target)} ({abs(round(s.t - anchor.t))} giây)")
        else:
            self.put(s, "", 0.4, "", f"chụp {where} các ảnh của {L(target)}, không có ảnh giấy chỉ mục",
                     [(target, f"ảnh chụp {where} thuộc {L(target)}")])


def _neighbours(hard, label, out):
    """Photos of a segment with neither a marker nor labels (before the first sheet, after a long pause or a folder
    change): the tray, suggesting the targets shot just before / after."""
    def placed(seg, last):
        got = [out[s.id]["target"] for s in seg if out.get(s.id, {}).get("target") and out[s.id]["conf"] >= TUNE["assign"]]
        return got[-1 if last else 0] if got else ""

    for n, seg in enumerate(hard):
        todo = [s for s in seg if s.id not in out or (not out[s.id]["target"] and not out[s.id]["why"])]
        if not todo:
            continue
        sugg = []
        for m, side in ((n - 1, "trước"), (n + 1, "sau")):
            target = placed(hard[m], m < n) if 0 <= m < len(hard) else ""
            if target:
                sugg.append((target, f"ảnh chụp liền {side} thuộc {label(target)}"))
        pause = n > 0 and seg[0].t is not None and hard[n - 1][-1].t is not None and seg[0].folder == hard[n - 1][-1].folder
        why = (f"chụp sau một quãng nghỉ {round((seg[0].t - hard[n - 1][-1].t) / 60)} phút, không có ảnh giấy / tem"
               if pause else "không có ảnh giấy / tem để biết thuộc mục nào")
        for s in todo:
            out[s.id] = placement("", 0.3, "", why, sugg, n, True)


# ---------- rows of one group ----------

def _label_words(ai: dict) -> set:
    """The words a label prints (`product` too, unless the photo was read with no printed words at all)."""
    product = "" if "text" in ai and not ai["text"] else ai.get("product") or ""
    return {w for w in _words(f"{product} {ai.get('text') or ''}") if len(w) > 2 and not w.isdigit()}


def _common_words(labels: list[tuple[dict, str]]) -> set:
    """Words / codes the labels of two or more rows print (maker, address, CE number): no help telling rows apart."""
    rows_of = defaultdict(set)
    for ai, row in labels:
        for w in _label_words(ai) | _tokens(ai):
            rows_of[w].add(row)
    return {w for w, r in rows_of.items() if len(r) > 1}


def _weak_other(words: set, cur: str, rows: list[dict]) -> str:
    """A row other than `cur` that the label's product names at least half of (and `cur`'s name does not)."""
    if not words:
        return ""

    def cover(row):
        name = _words(row["ten"])
        return len(name & words) / len(name) if name else 0.0

    this = next((cover(r) for r in rows if r["key"] == cur), 0.0)
    best = max((r for r in rows if r["key"] != cur), key=cover, default=None)
    return best["key"] if best and cover(best) >= 0.5 and this < 0.25 else ""


def _label_fit(ai: dict, rows: list[dict], mine: set, words: set):
    """fit(row, codes, words) of one label against the labels of a row: "match" when it shows one of their codes or
    enough of their words, "conflict" when it names another row, shows a REF / model unlike theirs or other words."""
    def fit(row, codes, row_words):
        if _overlap(mine, codes):
            return "match"
        if _weak_other(_words(ai.get("product")), row, rows) or _finer(ai, row, rows):
            return "conflict"
        own = {_code(ai.get(f)) for f in ("ref", "model")} - {""}
        if own and codes and not any(_same(c, t) for c in own for t in codes):
            return "conflict"
        shared = words & row_words
        if len(shared) >= 2 and len(shared) >= 0.3 * len(words):
            return "match"
        return "conflict" if len(words) >= 3 and len(row_words) >= 3 else ""
    return fit


def _row_steps(done: list[dict], rows: list[dict]) -> list[Step]:
    """Steps for one group's photos: markers and pointers, the label's own printed evidence, the AI's pick."""
    keys = {r["key"] for r in rows}
    names = {r["key"]: r["ten"] for r in rows}
    steps, labels = [], []
    for im in done:
        ai = im["ai"]
        s = Step(im["id"], taken(im), _folder(im))
        paper, (sheet, row) = is_paper(ai), sheet_row(ai, rows)
        if paper or sheet:
            # a marker is the sheet with the pen on a row: a sheet photo no row can be read off belongs to the current item
            ptr = ai.get("pointer") if ai.get("pointer") in keys else ""
            s.ptr, s.weak = (ptr, False) if ptr else (row, bool(row))
            s.marker = bool(s.ptr)
        elif not is_shipping(ai) and ai.get("photo") in LABEL_PHOTOS and any(ai.get(f) for f in ("sn", "ref", "lot", "model", "year", "product", "text")):
            printed = _code(ai.get("text")) + " " + _code(ai.get("model"))
            s.codes = _tokens(ai) | {m for m in map(_code, (r.get("model") for r in rows)) if len(m) >= 4 and m in printed}
            s.ref = _code(ai.get("ref"))
            labels.append((im, s))
        steps.append(s)
    noise = common_codes(steps)
    # a model printed on the labels of many items (the machine's, on each accessory) names none of them
    rows = [{**r, "model": ""} if _code(r.get("model")) in noise else r for r in rows]
    identifiers = defaultdict(dict)
    for r in rows:
        for field in ("model", "ref"):
            for value in re.split(r"[;,\n]+|\s+/\s+", r.get(field) or ""):
                c = _code(value)
                if len(c) >= 4:
                    identifiers[c][r["key"]] = f"{'REF' if field == 'ref' else 'model'} {value.strip()}"
    for im, s in labels:
        ai = im["ai"]
        s.matches = _identifier_rows(ai, identifiers)
        if len(s.matches) > 1 and ai.get("text"):
            named = _named(ai, rows)
            if named in s.matches:
                s.matches = {named: s.matches[named]}
        if len(s.matches) == 1:
            s.own, s.why = next(iter(s.matches.items()))
            s.level = PRINTED
        elif not s.matches:
            s.own = _named(ai, rows)
    anchors = [(im["ai"], s.own) for im, s in labels if s.own and im["ai"].get("text")]
    codes, common = _Codes(anchors, rows, noise), _common_words(anchors) | noise
    for im, s in labels:
        ai = im["ai"]
        s.codes, s.words = _tokens(ai) - common, _label_words(ai) - common
        s.serial, s.fit = bool(ai.get("sn")), _label_fit(ai, rows, s.codes, s.words)
        if s.matches:
            continue
        own = s.own
        row, code = codes.lookup(ai)
        if not own or codes.refines(own, row):
            own = row
        s.ai = _ai_kind(ai, keys) or ("" if own or ai.get("text") else _named(ai, rows, guess=True))
        if own:
            s.own, s.level = own, PRINTED if code else WORDS
            s.why = f"mã {code}" if code else f"tên “{names[own][:40]}”"
        elif s.ai:
            s.own, s.level, s.why = s.ai, AI, f"AI chọn {names[s.ai][:40]}"
    return steps


def _twins(rows: list[dict]) -> dict:
    """{row: rows within two lines of it on the sheet whose names share most words} – "… brain tissue" / "… ventricle"."""
    words = [_words(r["ten"]) for r in rows]
    out = {}
    for i, r in enumerate(rows):
        near = [j for j in (i + 1, i - 1, i + 2, i - 2) if 0 <= j < len(rows)]
        out[r["key"]] = [rows[j]["key"] for j in near if words[i] and words[j] and words[i] != words[j]
                         and len(words[i] & words[j]) >= 0.6 * len(words[i] | words[j])]
    return out


def _same_unit(done: list[dict], steps: list[Step], placed: dict, names: dict) -> None:
    """A serial number is one physical unit: a later shot of it belongs to the row it was first placed on. A serialised
    label with the main machine's own REF is the main machine shot again (misread serials included); so is one whose
    model is that REF and whose serial is one character off a main serial."""
    by_sn, main_refs = {}, set()
    for im, step in zip(done, steps):
        ai, p = im["ai"], placed.get(im["id"])
        sn = _code(ai.get("sn"))
        if not p or len(sn) < 4 or ai.get("photo") != "tem":
            continue
        ref = _code(ai.get("ref"))
        again = ref in main_refs or (_code(ai.get("model")) in main_refs and any(
            t == "main" and len(k) == len(sn) and sum(a != b for a, b in zip(k, sn)) == 1 for k, t in by_sn.items()))
        # A shared REF cannot establish a unit. Only an exact previous serial on a matching row can break a tie.
        home = by_sn.get(sn) or ("main" if "main" in names and again and not step.matches else "")
        if step.matches and home not in step.matches:
            home = ""
        if home and p["target"] != home and p["src"] != "user" and p["conf"] < 0.9:
            why = f"Kiểm tra: cùng serial / REF với tem đã chụp của mục {names.get(home, home)[:60]} – xếp về đó"
            p.update(target=home, conf=0.7, src="seq", why=why, flag=True, sugg=())
        if p["target"]:
            by_sn.setdefault(sn, p["target"])
            if p["target"] == "main" and len(ref) >= 4:
                main_refs.add(ref)


def resolve(images: list[dict], item: dict) -> dict:
    """{"kinds": {image_id: {"kind", "src", "note", "conf", "sugg", "seg"}}, "facts": {row_key: [label fields]}} for the
    group's finished photos. kind: the row, "other" = waits in the group's tray with ranked suggestions ([{kind, why}]);
    src: "tem" (printed on the label), "sheet" (the pen on the request sheet), "seq" (shooting order, or a doubtful
    placement: its note says why)."""
    rows = vision.labeled_rows(item)
    names = {r["key"]: r["ten"] for r in rows}
    done = [i for i in order(images) if i.get("status") == "done" and i.get("ai")]
    steps = _row_steps(done, rows)
    placed = segment(steps, lambda k: f"mục {names.get(k, k)[:60]}", [r["key"] for r in rows], _twins(rows))
    _same_unit(done, steps, placed, names)
    out = {}
    for im in done:
        p = placed.get(im["id"]) or placement()
        # Use the same verified destination for serial-free facts and serial chips.
        # A neighbouring sheet or timestamp cannot override a unique printed match.
        exact = im.get("exact_row")
        if exact in names and p["src"] != "user" and im["ai"].get("photo") in LABEL_PHOTOS:
            out[im["id"]] = {"kind": exact, "src": "tem", "note": "", "conf": 1.0, "sugg": [], "seg": p["seg"]}
            continue
        sugg = [{"kind": t, "why": why} for t, why in p["sugg"] if t in names]
        if p["target"]:
            src = "seq" if p["flag"] else p["src"] if p["src"] in ("tem", "sheet") else "seq"
            note = "" if src != "seq" else p["why"] if p["why"].startswith("Kiểm tra") else \
                ("Kiểm tra: " if p["flag"] else "Xếp theo thứ tự chụp: ") + p["why"]
            out[im["id"]] = {"kind": p["target"], "src": src, "note": note, "conf": p["conf"], "sugg": sugg, "seg": p["seg"]}
        else:
            hint = "; gợi ý: " + ", ".join(names[s["kind"]][:40] for s in sugg) if sugg else ""
            out[im["id"]] = {"kind": "other", "src": "seq", "note": f"Chưa xếp: {p['why'] or 'chưa rõ thuộc mục nào'}{hint}",
                             "conf": p["conf"], "sugg": sugg, "seg": p["seg"]}
    return {"kinds": out, "facts": row_facts(done, out, set(names))}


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


def row_facts(done: list[dict], kinds: dict, keys: Optional[set] = None) -> dict:
    """Per row, what each SN-less label placed on it shows (any of model / REF / LOT / year / maker / country – labels
    carry any subset). Labels with a serial become chips and carry their own fields; sheets and shipping labels show none."""
    found = {}
    for im in done:
        ai, k = im["ai"], (kinds.get(im["id"]) or {}).get("kind")
        if (not k or ai.get("sn") or ai.get("photo", "tem") not in LABEL_PHOTOS
                or (keys is not None and k not in keys) or is_paper(ai) or is_shipping(ai)):
            continue
        fact = {f: (ai.get(f) or "").strip() for f in FACT_FIELDS}
        if any(fact.values()):
            found.setdefault(k, []).append({**fact, "image": im["id"]})
    # Never rewrite a verified identifier to another label's more frequent prefix.
    # Legacy callers without per-photo evidence still need the old OCR fallback.
    verified = {im["id"] for im in done if im.get("verified_codes")}
    for facts in found.values():
        for f in ("ref", "lot"):
            canon = _canon([x[f] for x in facts])
            for x in facts:
                if x["image"] not in verified:
                    x[f] = canon.get(x[f], x[f])
    return found
