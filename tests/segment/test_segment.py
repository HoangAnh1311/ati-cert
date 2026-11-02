"""Shooting-order segmentation model (app/sequence.segment) on synthetic timelines, one check group per rule:
(a) segments start at a marker (sheet + pointer), a folder change or a long pause; (b) a segment takes the pointed
target unless a printed code says otherwise; (c) a segment without a marker takes what its labels show, else its
neighbours' – a pause is a boundary; (d) a lone contradicting label inside a run is a suspected misread; (e) every
decision has a reason and a confidence, doubtful ones go to the tray with ranked suggestions.
    python tests/segment/test_segment.py"""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from app import sequence
from app.sequence import PRINTED, WORDS, AI, USER, Step

fails = []


def check(name, got, want):
    if got != want:
        fails.append(f"{name}: {got!r} != {want!r}")


def L(t):
    return f"mục {t}"


def step(sid, t, ptr="", weak=False, own="", level=0, codes=(), words=(), ai="", serial=False, folder="", line=""):
    s = Step(sid, t, folder)
    s.marker, s.ptr, s.weak, s.line = bool(ptr), ptr, weak, line
    s.own, s.level, s.why = own, level, {PRINTED: f"mã {next(iter(codes), own)}", WORDS: "tên", AI: f"AI chọn {own}"}.get(level, "")
    s.codes, s.words, s.ai, s.serial = set(codes), set(words), ai or (own if level == AI else ""), serial
    return s


def sheet(sid, t, ptr, **kw):
    return step(sid, t, ptr=ptr, **kw)


def tem(sid, t, own, level=PRINTED, codes=None, **kw):
    return step(sid, t, own=own, level=level, codes=codes if codes is not None else ({f"C{own.upper()}1"} if level == PRINTED else ()), **kw)


def view(sid, t, **kw):
    return step(sid, t, **kw)


def seg(steps, order=()):
    return sequence.segment(steps, L, order)


def tgt(out, sid):
    return out[sid]["target"]


def sugg(out, sid):
    return [t for t, _ in out[sid]["sugg"]]


# (a) segments: a marker, a folder change, a long pause; one marker's photos share a segment
out = seg([sheet("s1", 0, "a1"), view("v1", 10), view("v2", 20), sheet("s2", 30, "a2"), view("v3", 40)])
check("a: marker splits", [out[i]["seg"] for i in ("s1", "v1", "v2", "s2", "v3")], [0, 0, 0, 1, 1])
check("a: pointer fills its segment", [tgt(out, i) for i in ("s1", "v1", "v2", "s2", "v3")], ["a1", "a1", "a1", "a2", "a2"])
out = seg([sheet("s1", 0, "a1"), view("v1", 10), view("v2", 10 + sequence.TUNE["gap_s"])])
check("a: pause splits", (out["v1"]["seg"], out["v2"]["seg"]), (0, 1))
out = seg([sheet("s1", 0, "a1", folder="A"), view("v1", 10, folder="A"), view("v2", 20, folder="B")])
check("a: folder splits", (out["v1"]["seg"], out["v2"]["seg"]), (0, 1))
check("a: after a pause / folder change nothing carries over", tgt(out, "v2"), "")

# (b) the pointed target, unless a printed code of another target says otherwise (then flagged)
out = seg([sheet("s1", 0, "a1"), tem("t1", 10, "a1"), view("v1", 20)])
check("b: pointer + agreeing label", (tgt(out, "t1"), out["t1"]["flag"], out["t1"]["src"]), ("a1", False, "tem"))
out = seg([sheet("s1", 0, "a1"), tem("t1", 10, "a2"), tem("t2", 20, "a2")])
check("b: printed code beats the pen", (tgt(out, "t1"), tgt(out, "t2")), ("a2", "a2"))
check("b: … flagged, reason names both", (out["t1"]["flag"], out["t1"]["why"].startswith("Kiểm tra")), (True, True))
check("b: … pen suggested", "a1" in sugg(out, "t1"), True)
out = seg([sheet("s1", 0, "a1"), tem("t1", 10, "a2", level=WORDS, words={"glucose"})])
check("b: words never beat the pen", (tgt(out, "t1"), out["t1"]["flag"], sugg(out, "t1")[:2]), ("a1", True, ["a1", "a2"]))
out = seg([sheet("s1", 0, "a1"), tem("t1", 10, "a2", level=AI), tem("t2", 20, "a2", level=AI)])
check("b: AI picks never beat the pen", (tgt(out, "t1"), out["t1"]["flag"], "a2" in sugg(out, "t1")), ("a1", True, True))
out = seg([sheet("s1", 0, "a1", weak=True), tem("t1", 10, "a2"), view("v1", 20)])
check("b: printed code beats a copied line", tgt(out, "t1"), "a2")
out = seg([sheet("s1", 0, "a1", weak=True), view("v1", 10)])
check("b: a copied line alone is doubtful -> tray", (tgt(out, "v1"), sugg(out, "v1")[:1]), ("", ["a1"]))

# (c) no marker: the labels' content decides; photos around it follow only within the pause limit
out = seg([sheet("s1", 0, "a1"), tem("t1", 10, "a1"), view("v1", 20), tem("t2", 30, "a2"), tem("t3", 40, "a2"), view("v2", 50)])
check("c: unmarked item by its printed codes", (tgt(out, "t2"), tgt(out, "t3")), ("a2", "a2"))
check("c: photo after its labels follows them", tgt(out, "v2"), "a2")
check("c: photo between two items -> tray, both suggested", (tgt(out, "v1"), sorted(sugg(out, "v1"))), ("", ["a1", "a2"]))
out = seg([tem("t1", 0, "a2"), tem("t2", 10, "a2"), view("v1", 20 + sequence.TUNE["gap_s"])])
check("c: unmarked start by printed codes", tgt(out, "t1"), "a2")
check("c: after a long pause no carry-over -> tray, previous suggested", (tgt(out, "v1"), sugg(out, "v1")[:1]), ("", ["a2"]))
out = seg([sheet("s1", 0, "a1"), tem("t1", 10, "a1"), tem("t2", 20, "a3", level=AI), tem("t3", 30, "a3", level=AI)])
check("c: an AI run after the item: a small unmarked item, flagged", (tgt(out, "t2"), out["t2"]["flag"]), ("a3", True))
out = seg([view("v1", 0), view("v2", 10)], order=["a1", "a2"])
check("c: nothing to go on -> tray", (tgt(out, "v1"), out["v1"]["conf"] < sequence.TUNE["assign"]), ("", True))

# (d) a lone contradicting label inside a run: suspected misread; a lone segment between two of one target
out = seg([sheet("s1", 0, "a1"), tem("t1", 10, "a1"), tem("t2", 20, "a1"), tem("x", 30, "a2"), tem("t3", 40, "a1"), tem("t4", 50, "a1")])
check("d: lone printed label -> tray", (tgt(out, "x"), out["x"]["why"].startswith("Nghi đọc nhầm")), ("", True))
check("d: … run suggested first, then its own", sugg(out, "x")[:2], ["a1", "a2"])
check("d: run continues across it", (tgt(out, "t2"), tgt(out, "t3")), ("a1", "a1"))
out = seg([sheet("s1", 0, "a1"), tem("t1", 10, "a1"), tem("t2", 20, "a1"), tem("x", 30, "a2", level=AI), tem("t3", 40, "a1"), tem("t4", 50, "a1")])
check("d: lone AI pick follows the run, flagged", (tgt(out, "x"), out["x"]["flag"]), ("a1", True))
out = seg([sheet("s1", 0, "a1"), tem("t1", 10, "a1", level=WORDS, words={"phaco"}), sheet("s2", 20, "a2"), view("v1", 30, ai="a1"),
           sheet("s3", 40, "a1"), tem("t2", 50, "a1", level=WORDS, words={"phaco"})])
check("d: lone pointed segment between one target's -> tray", (tgt(out, "s2"), tgt(out, "v1"), sugg(out, "v1")), ("", "", ["a1", "a2"]))

# (e) every decision: a reason and a confidence; tray = no target + ranked suggestions; placed below 0.75 = flagged
cases = [[sheet("s1", 0, "a1"), tem("t1", 10, "a2", level=WORDS), view("v1", 20), tem("t2", 30, "a3"), view("v2", 40 + 3600)],
         [view("v0", 0), sheet("s1", 5, "a1", weak=True), tem("t1", 10, "a2", level=AI), tem("t2", 20, "a1"), sheet("s2", 30, "a2")]]
for k, steps in enumerate(cases):
    out = seg(steps)
    for s in steps:
        p = out[s.id]
        check(f"e{k}: {s.id} has a reason", bool(p["why"]), True)
        check(f"e{k}: {s.id} conf in [0, 1]", 0 <= p["conf"] <= 1, True)
        if not p["target"]:
            check(f"e{k}: {s.id} tray has suggestions", bool(p["sugg"]) or not any(o.own or o.ptr for o in steps), True)
        elif p["conf"] < 0.75:
            check(f"e{k}: {s.id} doubtful placement flagged", p["flag"], True)
out = seg([sheet("s1", 0, "a1"), step("u", 10, own="a2", level=USER)])
check("e: the user's choice stands", (tgt(out, "u"), out["u"]["conf"]), ("a2", 1.0))

# stale pen: pointing at an earlier segment's line while the labels show other codes
out = seg([sheet("s1", 0, "a1"), tem("t1", 10, "a1"), sheet("s2", 20, "a2"), tem("t2", 30, "a2"),
           sheet("s3", 40, "a1"), tem("t3", 50, "a3", level=AI), tem("t4", 60, "a3", level=AI, codes={"Z9"})])
check("stale pen: tray, the labels' target first", (tgt(out, "t3"), sugg(out, "t3")), ("", ["a3", "a1"]))
check("stale pen: reason", "đọc nhầm dòng bút chỉ" in out["t3"]["why"], True)

# a pointer read in `repeat` separate visits is a copied line: only weak
steps = []
for v in range(sequence.TUNE["repeat"]):
    steps += [sheet(f"s{v}", 100 * v, "a6"), view(f"v{v}", 100 * v + 10), sheet(f"o{v}", 100 * v + 50, f"b{v}"), view(f"w{v}", 100 * v + 60)]
out = seg(steps)
check("repeated pointer: weak -> tray", tgt(out, "v0"), "")
check("repeated pointer: reason says so", "chép nhầm" in out["v0"]["why"] or "lần chụp giấy" in out["v0"]["why"], True)
check("other pointers stay", tgt(out, "w0"), "b0")

# re-shot sheet on the same line whose labels last time printed another target: that target goes on
out = seg([sheet("s1", 0, "a1"), tem("t1", 10, "a2"), tem("t2", 20, "a2"), sheet("s2", 30, "a1"), view("v1", 40)])
check("re-shot sheet inherits the printed target", tgt(out, "v1"), "a2")

# common codes: a code in the segments of `common` different items names none of them
steps, k = [], 0
for v, row in enumerate(["a1", "a2", "a3"]):
    steps += [sheet(f"s{v}", 100 * v, row), tem(f"t{v}", 100 * v + 10, "a1" if v else "a1", codes={"CE0051"})]
for s in steps:
    if s.id != "t0":
        s.own, s.level = "", 0
steps[1].own, steps[1].level = "a1", PRINTED
out = seg(steps)
check("common code: removed from every step", all("CE0051" not in s.codes for s in steps), True)
check("common code: pointer decides", (tgt(out, "t1"), tgt(out, "t2")), ("a2", "a3"))

# resolve-level detectors: a sheet read only from its text, shipping labels, a sheet with no readable pen
ROWS = [{"key": "a3", "ten": "Pedal điều khiển: 01 cái"}, {"key": "a16", "ten": "Bộ lưu điện UPS: 01 cái"}]
check("sheet_row: a '<row>: qty' line", sequence.sheet_row({"photo": "tem", "text": "Bộ lưu điện UPS: 01 cái"}, ROWS), (True, "a16"))
check("sheet_row: a label is no sheet", sequence.sheet_row({"photo": "tem", "text": "SANTAK Blazer 2200 Pro"}, ROWS)[0], False)
check("shipping: HAWB", sequence.is_shipping({"photo": "tem", "text": "HAWB 001/003 Kiện hàng 2/6"}), True)
check("shipping: device label", sequence.is_shipping({"photo": "tem", "text": "REF 111009 SN SE0407"}), False)
ITEM = {"ten_hang": "Máy mổ phaco", "model": "R-Evo", "phu_kien": [{"key": "a1", "ten": "Pedal điều khiển: 01 cái"},
                                                                   {"key": "a2", "ten": "Test chamber: 02 cái"}]}
imgs = [{"id": f"i{j}", "filename": f"IMG_{j}.JPG", "status": "done", "created_at": j, "ai": ai} for j, ai in enumerate([
    {"photo": "giay_to", "kind": "none", "pointer": "a1"}, {"photo": "khong_sn", "kind": "none"},
    {"photo": "giay_to", "kind": "none", "pointer": None, "text": ""}, {"photo": "khong_sn", "kind": "none"}])]
r = sequence.resolve(imgs, ITEM)
check("unpointed sheet is no marker: the item goes on", (r["kinds"]["i1"]["kind"], r["kinds"]["i3"]["kind"]), ("a1", "a1"))

print("\n".join(fails) or f"all segment checks pass ({len(fails)} fail)")
sys.exit(1 if fails else 0)
