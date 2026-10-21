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


