"""Fuse the several shots of one physical label within a group, check its serial against the request, and flag what
stays ambiguous instead of guessing (0/O, 1/I, 5/S, 8/B, 2/Z, 6/G look alike in most label fonts).

The vision model is the only reader. Inspectors shoot each label from several angles and every photo is read on its own,
so a blurry angle adds a misread serial next to the right one. Here the group's reads are clustered into labels:
- same serial up to look-alike characters, or the GS1 "(21)" AI glued in front, on compatible rows / models;
- or one dropped / added character or a near-confusable slip (1/7, 3/8, U/V…) for a lone weak read (low confidence, SN
  dropped by verify) whose value no other shot or the request supports, shot next to the label it joins. A chip read
  may only do so when the request lists the row's serials; digits one apart never count as a slip (sibling units of one
  model often carry sequential serials).
Each cluster takes a per-character weighted vote. A look-alike character is then fixed only when a constraint leaves one
valid reading: the request's serial list, a character every sibling serial of the row shares, 3+ siblings with a digit
there, or many confirmed serial shapes of that model / maker (learn()). Otherwise the label is flagged when the shots
disagree there, when it conflicts with weaker format evidence, or when the serial mixes both members of a look-alike
pair at positions no constraint settles. Rows with more serials than the request's quantity flag their outliers, and
a serial equal to a request model / REF code is flagged. When only the shots disagree, a focused re-read of the newest photo
(vision.reread, stored as ai["reread"]) settles it if it agrees with the vote; it never votes itself, and never clears a
font doubt (the model repeats the same misread: synth cases 26 / 27). A re-read that reads another value, or places the
number on packaging / a document, adds a flag.
Only serial shapes and single-character fixes are stored, never whole serials."""
import json
import re
from collections import Counter, defaultdict

from . import db, sequence, verify, vision

FOLD = verify.LOOKALIKE
LETTER = {"0": "O", "1": "I", "5": "S", "8": "B", "2": "Z", "6": "G"}
LOOK = set("ODQILSBZG") | set(LETTER)
NEAR = {frozenset(p.translate(FOLD)) for p in ("17", "38", "68", "08", "06", "09", "49", "UV", "CG", "EF", "PR", "MN", "KX", "HN", "UO", "CO")}
WEAK = 0.6
ADJACENT = 3
DROPPED = re.compile(r"Bỏ SN (\S+): không có ký hiệu")
STATS = "sn_stats:"


def _n(text: str) -> str:
    return re.sub(r"[^0-9A-Z]", "", (text or "").upper())


def _fold(n: str) -> str:
    return n.translate(FOLD)


def shape(n: str) -> str:
    return "".join("9" if c.isdigit() else "A" for c in n)


def _keys(model: str, maker: str) -> list[str]:
    out = []
    if len(_n(model)) >= 3:
        out.append("m:" + _n(model))
    if len(_n(maker)) >= 2:
        out.append("k:" + _n(maker))
    return out


def _weight(ai: dict, dropped: bool) -> float:
    if dropped:
        return 0.2
    try:
        w = max(0.1, min(1.0, float(ai.get("confidence") or 0)))
    except (TypeError, ValueError):
        w = 0.1
    return w * 0.6 if "kiểm tra" in (ai.get("check") or "") else w


def _reads(images: list[dict], kinds: dict) -> list[dict]:
    out, pos = [], 0
    for im in sequence.order([i for i in images if i.get("status") == "done" and i.get("ai")]):
        ai = im["ai"]
        kind = (kinds.get(im["id"]) or {}).get("kind") or ai.get("kind") or ""
        sns = [s for s in ai.get("sn_list") or [] if s] or ([ai["sn"]] if ai.get("sn") else [])
        dropped = not sns and (ai.get("dropped_sn") or (DROPPED.search(ai.get("check") or "") or [None, ""])[1])
        if dropped:
            sns = [dropped]
        if not sns:
            continue
        base = {"img": im["id"], "kind": kind, "model": _n(ai.get("model")), "ref": _n(ai.get("ref")), "maker": ai.get("maker") or "",
                "pos": pos, "dropped": bool(dropped), "reread": False, "single": len(sns) == 1}
        for idx, raw in enumerate(sns):
            if len(_n(raw)) >= 4:
                out.append({**base, "idx": idx, "raw": raw.strip(), "n": _n(raw), "w": _weight(ai, bool(dropped))})
        again = ai.get("reread") or {}
        if len(_n(again.get("sn"))) >= 4 and not dropped and len(sns) == 1:
            out.append({**base, "idx": -1, "raw": again["sn"].strip(), "n": _n(again["sn"]), "w": 1.0, "reread": True,
                        "where": again.get("where") or ""})
        pos += 1
    return out


def _code_ok(a: str, b: str) -> bool:
    if not a or not b or a in b or b in a:
        return True
    return verify._lev_at_most(_fold(a), _fold(b), max(1, min(len(a), len(b)) // 4))


def _compatible(a: dict, b: dict, rows: set) -> bool:
    if a["kind"] != b["kind"] and a["kind"] in rows and b["kind"] in rows:
        return False
    return _code_ok(a["model"], b["model"]) and _code_ok(a["ref"], b["ref"])


def _same(a: str, b: str) -> bool:
    return (len(a) == len(b) and _fold(a) == _fold(b)) or a == "21" + b or b == "21" + a


def _slip(a: str, b: str) -> bool:
    """One dropped / added character, or one near-confusable substitution (look-alikes folded first)."""
    if min(len(a), len(b)) < 6:
        return False
    fa, fb = _fold(a), _fold(b)
    if len(fa) == len(fb):
        diff = [(x, y) for x, y in zip(fa, fb) if x != y]
        return len(diff) == 1 and frozenset(diff[0]) in NEAR
    if abs(len(fa) - len(fb)) != 1:
        return False
    long, short = (fa, fb) if len(fa) > len(fb) else (fb, fa)
    return any(long[:i] + long[i + 1:] == short for i in range(len(long)))


def _docs(item: dict, kind: str) -> list[str]:
    if kind == "main":
        values = item.get("sn_doc") or []
    else:
        acc = next((a for a in item.get("phu_kien") or [] if a.get("key") == kind), None)
        values = (acc or {}).get("sn_doc") if acc else [v for a in [item, *(item.get("phu_kien") or [])] for v in a.get("sn_doc") or []]
    return [v for v in values or [] if isinstance(v, str) and len(_n(v)) >= 4]


def _clusters(reads: list[dict], rows: set, item: dict) -> list[list[dict]]:
    parent = list(range(len(reads)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, a in enumerate(reads):
        for j in range(i + 1, len(reads)):
            b = reads[j]
            if (a["img"] == b["img"] and b["reread"] and a["idx"] == 0) or (_same(a["n"], b["n"]) and _compatible(a, b, rows)) or (
                    a["n"] == b["n"] and (a["kind"] == b["kind"] or a["kind"] not in rows or b["kind"] not in rows)):
                parent[find(j)] = find(i)
    # a weak read whose value nothing else supports may join the one supported label shot next to it
    shots = [r for r in reads if not r["reread"]]
    folds = Counter(_fold(r["n"]) for r in shots if not r["dropped"])
    strong = {_fold(r["n"]) for r in shots if r["w"] >= WEAK and not r["dropped"]}
    doc = {_fold(_n(v)) for k in {r["kind"] for r in reads} for v in _docs(item, k)}
    supported = lambda f: f in strong or f in doc or folds[f] >= 2  # noqa: E731
    # a chip read only when the request lists the row's serials (a weak but correct read of a sibling unit would vanish);
    # an SN-less shot's dropped number always may: it only adds a photo to a label
    for i, a in enumerate(reads):
        if a["reread"] or a["w"] >= WEAK or supported(_fold(a["n"])) or any(find(i) == find(j) for j in range(len(reads)) if j != i):
            continue
        near = [j for j, b in enumerate(reads) if j != i and not b["reread"] and abs(a["pos"] - b["pos"]) <= ADJACENT
                and supported(_fold(b["n"])) and (a["dropped"] or _fold(b["n"]) in doc) and _slip(a["n"], b["n"]) and _compatible(a, b, rows)]
        if len({_fold(reads[j]["n"]) for j in near}) == 1:
            parent[find(i)] = find(near[0])
    groups = defaultdict(list)
    for i, r in enumerate(reads):
        groups[find(i)].append(r)
    return list(groups.values())


def _vote(members: list[dict]) -> tuple[str, list[dict]]:
    """Per-character weighted vote over the cluster's reads of the winning length (the GS1 "21" glue loses)."""
    lengths = Counter()
    for r in members:
        lengths[len(r["n"])] += r["w"]
    size = max(lengths, key=lambda k: (lengths[k], -k))
    same = [r for r in members if len(r["n"]) == size]
    votes = [defaultdict(float) for _ in range(size)]
    for r in same:
        for i, c in enumerate(r["n"]):
            votes[i][c] += r["w"]
    return "".join(max(v, key=lambda c: (v[c], c.isdigit())) for v in votes), same


def _classes(values: list[str], size: int, i: int) -> Counter:
    return Counter("9" if v[i].isdigit() else "A" for v in values if len(v) == size)


def _prior(i: int, size: int, docs: list[str], siblings: list[str], learned: Counter) -> tuple[str, bool, str]:
    """(class 9 / A, strong, source) of position i when the document, the row's other serials or confirmed shapes agree.
    Strong: the document, or 3+ siblings all with a digit there. Letters are weak evidence: 26 of 36 symbols, so a few
    random alphanumeric serials (Dell tags) are often all letters at one position by chance."""
    c = _classes(docs, size, i)
    if len(c) == 1:
        return next(iter(c)), True, "SN trong file yêu cầu"
    same = [s for s in siblings if len(s) == size]
    c = _classes(same, size, i)
    if len(c) == 1 and len(same) >= 2:
        return next(iter(c)), "9" in c and len(same) >= 3, "các SN cùng dòng"
    total = sum(n for s, n in learned.items() if len(s) == size)
    if total >= 3:
        digit = sum(n for s, n in learned.items() if len(s) == size and s[i] == "9")
        for cls, n in (("9", digit), ("A", total - digit)):
            if n >= 0.9 * total:
                return cls, cls == "9" and total >= 5 and n >= 0.95 * total, "mẫu SN đã xác nhận"
    return "", False, ""


def _settle(value: str, same: list[dict], siblings: list[str], docs: list[str], shapes: Counter) -> tuple[str, list[str], list[str], bool]:
    """(value, fixes, look-alike doubts, whether the doubts are only shots disagreeing) for one label's voted serial."""
    chars, fixes, doubts, settled, splits = list(value), [], [], set(), 0
    for i, c in enumerate(value):
        if c not in LOOK:
            continue
        shots = {r["img"] for r in same if r["n"][i] == c}
        # a weak dissenting shot against confident ones is noise, not a split
        split = 3 * sum(r["w"] for r in same if r["n"][i] != c and r["n"][i].translate(FOLD) == c.translate(FOLD)) >= sum(
            r["w"] for r in same if r["n"][i] == c)
        size = sum(len(s) == len(chars) for s in siblings)
        fixed = {s[i] for s in siblings if len(s) == len(chars)}
        if size >= 2 and len(fixed) == 1 and next(iter(fixed)).translate(FOLD) == c.translate(FOLD):
            s = next(iter(fixed))
            if s != c and len(shots) < 3:
                chars[i] = s
                fixes.append(f"{c}→{s} (ký tự {i + 1}) theo các SN cùng dòng")
            elif s != c:
                doubts.append(f"ký tự {i + 1} đọc {c}, các SN cùng dòng có {s}")
            settled.add(i)
            continue
        if size == 1 and len(fixed) == 1 and next(iter(fixed)) != c and next(iter(fixed)).translate(FOLD) == c.translate(FOLD):
            doubts.append(f"ký tự {i + 1} đọc {c}, SN cùng dòng có {next(iter(fixed))}")
            continue
        cls, strong, source = _prior(i, len(chars), docs, siblings, shapes)
        wrong = bool(cls) and c.isdigit() != (cls == "9")
        if strong:
            settled.add(i)
            if wrong and len(shots) < 3:
                if cls == "9":
                    chars[i] = c.translate(FOLD)
                else:
                    seen = Counter(r["n"][i] for r in same if r["n"][i].isalpha() and r["n"][i].translate(FOLD) == c)
                    seen = seen or Counter(s[i] for s in siblings if len(s) == len(chars) and s[i].isalpha() and s[i].translate(FOLD) == c)
                    chars[i] = seen.most_common(1)[0][0] if seen else LETTER.get(c, c)
                fixes.append(f"{c}→{chars[i]} (ký tự {i + 1}) theo {source}")
            elif wrong:
                doubts.append(f"ký tự {i + 1} đọc {c}, {source} cho thấy {'số' if cls == '9' else 'chữ'}")
        elif wrong:
            doubts.append(f"ký tự {i + 1} đọc {c}, {source} gợi ý {'số' if cls == '9' else 'chữ'}")
        elif split:
            doubts.append(f"các ảnh đọc khác nhau ở ký tự {i + 1}")
            splits += 1
        elif cls:
            settled.add(i)
    value = "".join(chars)
    # a look-alike letter between digits: nothing around it tells letter from digit
    lone = [i for i in range(1, len(value) - 1) if value[i] in LETTER.values() and i not in settled
            and value[i - 1].isdigit() and value[i + 1].isdigit()]
    if lone:
        doubts.append(f"chữ {', '.join(f'{value[i]} (ký tự {i + 1})' for i in lone)} nằm giữa các số")
    return value, fixes, doubts, splits == len(doubts)


def _misfit(value: str, siblings: list[str]) -> str:
    """Why the serial does not fit the row's other serials: another length than all of them, or another character in the
    prefix they all share (3+ siblings, or a typical misread such as 1/7, 3/8)."""
    if len(siblings) < 2:
        return ""
    if len({len(s) for s in siblings}) == 1 and len(siblings[0]) != len(value):
        return f"{len(value)} ký tự, các SN cùng dòng có {len(siblings[0])}"
    same = [s for s in siblings if len(s) == len(value)]
    if len(same) < 2:
        return ""
    for i, c in enumerate(value):
        col = {s[i] for s in same}
        if len(col) > 1:
            break
        s = next(iter(col))
        if _fold(s) != _fold(c) and (len(same) >= 3 or frozenset(_fold(s + c)) in NEAR):
            return f"ký tự {i + 1} là {c}, các SN cùng dòng đều là {s}"
    return ""


def _format(template: str, n: str) -> str:
    chars = iter(n)
    return "".join(next(chars) if re.match(r"[0-9A-Za-z]", c) else c for c in template)


def _capacity(item: dict, kind: str, units: int) -> int:
    if kind == "main":
        return units
    acc = next((a for a in item.get("phu_kien") or [] if a.get("key") == kind), {})
    try:
        per = max(1, round(float(acc.get("sl_moi_may") or 1)))
    except (TypeError, ValueError):
        per = 1
    return units * per


def resolve(images: list[dict], item: dict, kinds: dict = None, learned: dict = None, units: int = 0) -> dict:
    """{image_id: entry} for the group's images whose fused serial differs from their own read or whose label is flagged.
    entry: "sn" [fused value per read], "attach" (an SN-less photo whose dropped serial belongs to that label), "note",
    "flag" [why each read's label needs a look, "" when it does not], "reread" {"sn", "doubt"}: a focused re-read of this
    photo (vision.reread) could settle the label's look-alike doubt.
    units: the group's quantity (0 = unknown, no quantity check)."""
    kinds, learned = kinds or {}, learned or {}
    rows = {r["key"] for r in vision.labeled_rows(item)}
    reads = _reads(images, kinds)
    clusters = [c for c in _clusters(reads, rows, item) if not all(r["dropped"] or r["reread"] for r in c)]
    first = [_vote([r for r in c if not r["reread"]]) for c in clusters]
    codes = verify.known_codes(item)
    labels = []
    for ci, members in enumerate(clusters):
        value, same = first[ci]
        head = max((r for r in same if not r["reread"]), key=lambda r: (r["n"] == value, r["w"]), default=same[0])
        kind = Counter(r["kind"] for r in members if r["kind"] in rows).most_common(1)
        kind = kind[0][0] if kind else head["kind"]
        docs = [_n(v) for v in _docs(item, kind)]
        template, fixes, doubts, flags, shaky = head["raw"], [], [], [], False
        doc = next((d for d in docs if len(d) == len(value) and _fold(d) == _fold(value)), None)
        if doc:
            template = next(v for v in _docs(item, kind) if _n(v) == doc)
            if doc != value:
                fixes.append("theo SN trong file yêu cầu")
            value = doc
        else:
            near = [(k, other) for k, other in enumerate(clusters) if k != ci and any(
                r["kind"] == kind and not r["dropped"] and _code_ok(r["model"], head["model"]) for r in other)]
            siblings = [first[k][0] for k, _ in near]
            shapes = Counter()
            for key in _keys(head["model"], head["maker"]):
                if learned.get(key):
                    shapes = Counter(learned[key])
                    break
            value, fixes, doubts, shaky = _settle(value, same, siblings, docs, shapes)
            misfit = _misfit(value, [first[k][0] for k, other in near if max(r["w"] for r in other) >= WEAK])
            if misfit:
                flags.append(f"SN khác dạng các SN cùng dòng ({misfit})")
        again = [r for r in members if r["reread"]]
        # a second look settles shots that disagree; a font doubt it would only repeat (the model misreads it the same way)
        if doubts and shaky and again and all(r["n"] == value for r in again):
            fixes.append("AI đọc lại: khớp")
            doubts = []
        if doubts:
            flags.append(f"SN dễ nhầm ({'; '.join(doubts)})")
        for r in again:
            if r["n"] != value:
                flags.append(f"AI đọc lại ra {r['raw']}")
        if any(r.get("where") in ("packaging", "document") for r in again):
            flags.append("AI đọc lại: số này in trên bao bì / giấy tờ, không phải tem thiết bị")
        if len(value) >= 4 and any(_fold(value) in c for c in codes):
            flags.append("SN trùng model / ký mã hiệu trong yêu cầu")
        labels.append({"members": members, "value": value, "template": template, "fixes": fixes, "flags": flags, "kind": kind,
                       "doubt": "; ".join(doubts) if shaky and doubts and not again and head["w"] >= WEAK else ""})
    if units:
        by_row = defaultdict(list)
        for lab in labels:
            if lab["kind"] in rows:
                by_row[lab["kind"]].append(lab)
        for kind, labs in by_row.items():
            extra = len(labs) - _capacity(item, kind, units)
            if extra <= 0:
                continue
            common = Counter(len(lab["value"]) for lab in labs).most_common(1)[0][0]
            rank = sorted(labs, key=lambda lab: (len(lab["value"]) == common, max(r["w"] for r in lab["members"]) >= WEAK,
                                                len({r["img"] for r in lab["members"] if not r["reread"]}),
                                                sum(r["w"] for r in lab["members"])))
            for lab in rank[:extra]:
                lab["flags"].append("dòng này có nhiều SN hơn số lượng yêu cầu – có thể là số trên bao bì / chụp nhầm")
    out = {}
    for lab in labels:
        value, members, fixes = lab["value"], lab["members"], lab["fixes"]
        fused = _format(lab["template"], value) if len(_n(lab["template"])) == len(value) else value
        shots = len({r["img"] for r in members if not r["reread"]})
        flag = "; ".join(lab["flags"])
        for r in members:
            if r["reread"] or (r["n"] == value and not flag):
                continue
            entry = out.setdefault(r["img"], {})
            note = "; ".join(filter(None, [
                f"Gộp {shots} ảnh chụp cùng tem: ảnh này đọc {r['raw']}, lấy {fused}" if shots > 1 and r["n"] != value else "",
                f"SN sửa {', '.join(fixes)}" if fixes and r["n"] != value else "",
            ]))
            if r["dropped"]:
                if r["n"] != value:
                    entry.update(attach=fused, note=note)
                continue
            entry.setdefault("sn", {})[r["idx"]] = fused
            entry["note"] = "; ".join(filter(None, [entry.get("note"), note]))
            if flag:
                entry.setdefault("flag", {})[r["idx"]] = flag
        for r in members if lab["doubt"] else []:
            if not r["reread"] and not r["dropped"] and r["single"]:
                out.setdefault(r["img"], {})["reread"] = {"sn": r["raw"], "doubt": lab["doubt"]}
    by_id = {i["id"]: i for i in images}
    for image_id, entry in out.items():
        ai = by_id[image_id]["ai"]
        own = [s for s in ai.get("sn_list") or [] if s] or [ai.get("sn") or ""]
        if "sn" in entry:
            entry["sn"] = [entry["sn"].get(k, s) for k, s in enumerate(own)]
            if [_n(s) for s in entry["sn"]] == [_n(s) for s in own]:
                del entry["sn"]
        if "flag" in entry:
            entry["flag"] = [entry["flag"].get(k, "") for k in range(len(own))]
        if not entry.get("note"):
            entry.pop("note", None)
    return {k: v for k, v in out.items() if v.get("sn") or v.get("attach") or v.get("flag")}


# ---------- learned serial shapes ----------

def cert_stats(data: dict, exported: bool) -> dict:
    """Serial shapes (9 = digit, A = letter) per model / maker of the reviewed chips, plus the look-alike fixes reviewers made
    (AI value -> their value, as positions and characters only)."""
    shapes, fixes = defaultdict(Counter), []
    chips = data.get("chips") or {}
    for group in data.get("groups") or []:
        for cols in (group.get("cells") or {}).values():
            for chip in (chips.get(cid) for col in cols for cid in col):
                sn = _n((chip or {}).get("sn"))
                if len(sn) < 4:
                    continue
                ai = _n((chip.get("ai0") or {}).get("sn"))
                edited = bool(chip.get("ai0")) and ai != sn
                if not (exported or chip.get("userConfirmed") or edited):
                    continue
                keys = _keys(chip.get("model"), chip.get("maker"))
                for key in keys:
                    shapes[key][shape(sn)] += 1
                if edited and ai and len(fixes) < 50:
                    subs = [[i, a, b] for i, (a, b) in enumerate(zip(ai, sn)) if a != b] if len(ai) == len(sn) else []
                    fixes.append({"key": keys[0] if keys else "", "ai": shape(ai), "user": shape(sn), "subs": subs[:4],
                                  "look": bool(subs) and all(a.translate(FOLD) == b.translate(FOLD) for _, a, b in subs)})
    return {"shapes": {k: dict(v) for k, v in shapes.items()}, "fixes": fixes}


def learn(cert_id: str, data: dict, exported: bool = False) -> None:
    stats = cert_stats(data, exported)
    key = STATS + cert_id
    if not stats["shapes"] and not stats["fixes"]:
        if db.kv_get(key) is not None:
            db.execute("DELETE FROM kv WHERE key=?", (key,))
        return
    if db.kv_get(key) != stats:
        db.kv_set(key, stats)


def forget(cert_id: str) -> None:
    db.execute("DELETE FROM kv WHERE key=?", (STATS + cert_id,))


def _all_stats() -> list[dict]:
    return [json.loads(r["value"]) for r in db.query("SELECT value FROM kv WHERE key LIKE ?", (STATS + "%",))]


def patterns() -> dict:
    out = defaultdict(Counter)
    for stats in _all_stats():
        for key, counts in (stats.get("shapes") or {}).items():
            out[key].update(counts)
    return {k: dict(v) for k, v in out.items()}


def fix_summary() -> list:
    pairs = Counter(f"{a}→{b}" for stats in _all_stats() for f in stats.get("fixes") or [] for _, a, b in f.get("subs") or [])
    return pairs.most_common(20)
