"""Shooting-order pass (app/sequence.py): pointer sheet photos fill in labels nothing printed places, a pointer and an
AI pick that disagree send the label to the tray, and filling stops as soon as the inspector seems to have moved on
without re-shooting the sheet. "tray" = kind "other" with an "Unassigned" note (the group's tray, with suggestions).
    python tests/labels/test_sequence.py"""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from app import sequence, vision

ITEM = {"ten_hang": "Máy xét nghiệm sinh hoá", "model": "AU480", "phu_kien": [
    {"key": "a1", "ten": "+ ALT: 0,25 hộp"}, {"key": "a2", "ten": "+ AST: 0,25 hộp"}, {"key": "a3", "ten": "+ GLUCOSE: 0,25 hộp"},
    {"key": "a4", "ten": "Máy tính (hãng gửi kèm)", "model": "OptiPlex 7010", "co_tem": True}, {"key": "a5", "ten": "Bộ lưu điện 6kVA"}]}
n = 0


def img(ai, name=None):
    global n
    n += 1
    return {"id": f"i{n}", "filename": name or f"IMG_{6500 + n}.JPG", "status": "done", "created_at": n, "ai": ai}


def paper(key):
    return img({"photo": "giay_to", "kind": "none", "pointer": key})


def label(product="", kind="none", sn="", ref="", lot="", model="", photo=None):
    return img({"photo": photo or ("tem" if sn else "khong_sn"), "kind": kind if sn else "none", "kind_ai": kind, "sn": sn,
                "ref": ref, "lot": lot, "model": model, "product": product})


fails = []


def check(name, got, want):
    if got != want:
        fails.append(f"{name}: {got!r} != {want!r}")


def got(r, i, field="kind"):
    return r["kinds"].get(i, {}).get(field, "")


def run(imgs):
    return sequence.resolve(imgs, ITEM)


def tray(r, i):
    """Not placed: the photo waits in the group's tray ("other") with an "Unassigned" note."""
    k = r["kinds"].get(i, {})
    return "tray" if k.get("kind") == "other" and k.get("note", "").startswith("Chưa xếp") else k.get("kind", "")


# 1. pointer fills a label the AI could not place (no product text, kind none)
seqs = [paper("a2"), label(ref="OSR6109"), label(ref="OSR6109")]
r = run(seqs)
check("pointer fill", [r["kinds"][i["id"]]["kind"] for i in seqs[1:]], ["a2", "a2"])
check("pointer fill src", r["kinds"][seqs[1]["id"]]["src"], "seq")
check("facts vote", r["facts"]["a2"][0]["ref"], "OSR6109")

# 2. a label printing its row's code wins over the pointer (pointer misread one line off), flagged; a name only in the
#    AI's product line (nothing transcribed) is no code: the pointer stays, flagged, the named row suggested
seqs = [paper("a2"), label("Creatinine"), label("GLUCOSE", ref="OSR6221")]
seqs[2]["ai"]["text"] = "GLUCOSE OSR6221"
r = run(seqs)
check("named beats pointer", (r["kinds"][seqs[2]["id"]]["kind"], r["kinds"][seqs[2]["id"]]["note"][:8]), ("a3", "Kiểm tra"))
seqs = [paper("a2"), label("GLUCOSE", ref="OSR6221")]
r = run(seqs)
k = r["kinds"][seqs[1]["id"]]
check("unprinted name vs pointer", (k["kind"], k["note"][:8], [x["kind"] for x in k["sugg"]]), ("a2", "Kiểm tra", ["a2", "a3"]))

# 3. an AI pick against the pointer: an AI pick is no printed evidence -> the pointer stays, flagged, both suggested
seqs = [paper("a1"), label("Bộ lưu điện", kind="a5", sn="KS2628002B9006", model="UPS6K")]
r = run(seqs)
k = r["kinds"][seqs[1]["id"]]
check("AI pick vs pointer", (k["kind"], k["note"][:8], [x["kind"] for x in k["sugg"]]), ("a1", "Kiểm tra", ["a1", "a5"]))

# 4. moved to another item without re-shooting the sheet: product differs from the segment's labels -> not filled
seqs = [paper("a1"), label("ALT", ref="OSR6107"), label("ALT", ref="OSR6107"), label("Recovery Media", ref="X1"), label(ref="Y2")]
r = run(seqs)
check("segment labels", [r["kinds"][i["id"]]["kind"] for i in seqs[1:3]], ["a1", "a1"])
check("moved not filled", tray(r, seqs[3]["id"]), "tray")
check("after move stale", tray(r, seqs[4]["id"]), "tray")

# 5. a label with a serial is not placed by sandwich (no pointer), only by the AI / its own text
seqs = [label("Máy xét nghiệm sinh hoá", kind="main", sn="2026101173", model="AU480"),
        label("Thiết bị lạ", kind="other", sn="PKRLQ42003019"),
        label("Máy xét nghiệm sinh hoá", kind="main", sn="2026101175", model="AU480")]
r = run(seqs)
check("sn not sandwiched", tray(r, seqs[1]["id"]), "tray")

# 6. "Computer" names a4 once generic words are ignored
r = run([x := label("Máy tính", kind="other", sn="PKRLQ42003019")])
check("generic words", r["kinds"][x["id"]]["kind"], "a4")

# 7. capture order: camera counter, not upload order; EXIF time when every photo has one
a, b = {"filename": "IMG_6518.JPG", "created_at": 1}, {"filename": "IMG_6517.JPG", "created_at": 2}
check("camera order", [i["filename"] for i in sequence.order([a, b])], ["IMG_6517.JPG", "IMG_6518.JPG"])
a2, b2 = {**a, "taken_src": "exif", "taken_at": 10}, {**b, "taken_src": "exif", "taken_at": 20}
check("exif order", [i["filename"] for i in sequence.order([a2, b2])], ["IMG_6518.JPG", "IMG_6517.JPG"])

# 8. a request-sheet photo the AI took for a label
check("paper qty", sequence.is_paper({"photo": "khong_sn", "product": "ISE MID STANDARD: 0,25 hộp"}), True)
check("label qty", sequence.is_paper({"photo": "khong_sn", "text": "Quy cách: 1 hộp x 4 lọ"}), False)
check("label sn", sequence.is_paper({"photo": "tem", "sn": "123", "text": "Chân đế: 01 cái"}), False)

# 9. misread variants of a REF collapse onto the majority, two real LOTs stay apart
seqs = [paper("a3"), label(ref="OSR6134", lot="2643"), label(ref="OSR6134", lot="2646"), label(ref="OSR613402", lot="2643")]
r = run(seqs)
check("ref variants", sorted({f["ref"] for f in r["facts"]["a3"]}), ["OSR6134"])
check("two lots", sorted({f["lot"] for f in r["facts"]["a3"]}), ["2643", "2646"])

# 10. pointer key check against the copied line
rows = vision.labeled_rows(ITEM)
check("pointer line fix", vision.pointer_key({"pointed": True, "line": "+ GLUCOSE: 0,25 hộp", "key": "a1"}, rows), "a3")
check("pointer kept", vision.pointer_key({"pointed": True, "line": "", "key": "a2"}, rows), "a2")
check("not pointed", vision.pointer_key({"pointed": False, "line": "ALT", "key": "a1"}, rows), "")
near = [{"key": "a5", "ten": "Đầu tip rửa hút", "model": ""}, {"key": "a6", "ten": "Tay cầm rửa hút", "model": ""},
        {"key": "a9", "ten": "Giấy tỳ cằm", "model": ""}]
check("copied line names a row exactly -> that row, not a near name",
      vision.pointer_key({"pointed": True, "line": "Tay cầm rửa hút: 02 cái", "key": "a5"}, near), "a6")
check("pointer on a heading -> no row", vision.pointer_key({"pointed": True, "line": "Cam kết cung cấp", "key": "a9"}, near), "")

# 11. the AI's product copies a row name the label does not print -> not the label's own evidence
x = img({"photo": "tem", "kind": "other", "sn": "CN0KXMK7", "product": "Máy tính (hãng gửi kèm)", "text": "DELL P2219H 100-240V CN-0KXMK7"})
r = run([x])
check("product not printed", tray(r, x["id"]), "tray")
x = img({"photo": "tem", "kind": "other", "sn": "PK1", "product": "Máy tính", "text": "Máy tính để bàn / Desktop computer"})
r = run([x])
check("product printed", r["kinds"][x["id"]]["kind"], "a4")

# 12. moved on without re-shooting: a REF-only label whose REF is unlike the segment's stays unplaced, with a note
alt = dict(product="ALT", ref="OSR6107")
seqs = [paper("a1"), label(**alt), label(ref="OSR6999")]
seqs[1]["ai"]["text"], seqs[2]["ai"]["text"] = "ALT OSR6107", "OSR6999 LOT 4410"
r = run(seqs)
check("ref unlike segment", tray(r, seqs[2]["id"]), "tray")
check("ref unlike note", got(r, seqs[2]["id"], "note").startswith("Chưa xếp"), True)

# 13. a REF-only label takes the row of the labels that print the same REF and name their row
seqs = [label("GLUCOSE", ref="OSR6121"), paper("a1"), label(ref="OSR6121")]
seqs[0]["ai"]["text"], seqs[2]["ai"]["text"] = "GLUCOSE OSR6121", "OSR6121 LOT 77"
r = run(seqs)
check("code sibling", (got(r, seqs[2]["id"], "kind"), got(r, seqs[2]["id"], "note")[:8]), ("a3", "Kiểm tra"))

# 14. "HDL-CHOLESTEROL" printed on a label after the CHOLESTEROL row's labels is the finer row, not the segment's
CHOL = {"ten_hang": "Máy xét nghiệm", "model": "AU480", "phu_kien": [
    {"key": "a1", "ten": "+ CHOLESTEROL: 0,25 hộp"}, {"key": "a2", "ten": "+ HDL-CHOLESTEROL: 0,25 hộp"}]}
seqs = [paper("a1"), label("CHOLESTEROL", ref="OSR6116"), label()]
seqs[1]["ai"]["text"], seqs[2]["ai"]["text"] = "CHOLESTEROL OSR6116 4x15 mL", "HDL-CHOLESTEROL 2x27 mL"
check("finer row", tray(sequence.resolve(seqs, CHOL), seqs[2]["id"]), "tray")

# 15. request-sheet lines vs importer stickers
check("sheet lot", sequence.is_paper({"photo": "khong_sn", "text": "Số lot: 2643"}), True)
batch = {"photo": "khong_sn", "text": "Số lot: 2643", "lot": "2643"}
check("grounded lot-only sticker", sequence.is_paper(batch), False)
check("live lot-only sticker", sequence.vision.looks_like_sheet(dict(batch, photo="tem")), False)
check("unverified lot heading", sequence.is_paper(dict(batch, lot="8888")), True)
check("sheet with real lot and quantity", sequence.is_paper(dict(batch, text="Số lot: 2643\n+ ALT: 01 hộp")), True)
check("explicit sheet with lot", sequence.is_paper(dict(batch, photo="giay_to")), True)
check("lot survives placement", sequence.row_facts([{"id": "p", "ai": batch}], {"p": {"kind": "a1"}})["a1"][0]["lot"], "2643")
check("sheet main", sequence.is_paper({"photo": "khong_sn", "text": "Máy chính: Máy xét nghiệm AU480"}), True)
check("sheet fraction", sequence.is_paper({"photo": "khong_sn", "text": "+ ALT: 0,25 hộp x2"}), True)
check("importer sticker", sequence.is_paper({"photo": "khong_sn", "text": "Màn hình LG. Định lượng : 1 chiếc"}), False)

# 16. a model the AI copied from the row but the label does not print names nothing
x = img({"photo": "tem", "kind": "other", "sn": "CN0KXMK7", "model": "OptiPlex 7010", "text": "DELL P2219H 100-240V CN-0KXMK7"})
check("model not printed", tray(run([x]), x["id"]), "tray")

# 17. the maker's name every row's labels print does not keep a segment alive
seqs = [label("GLUCOSE", ref="OSR6121"), paper("a1"), label(**alt), label()]
seqs[0]["ai"]["text"] = "GLUCOSE OSR6121 Beckman Coulter"
seqs[2]["ai"]["text"] = "ALT OSR6107 Beckman Coulter Alanine Aminotransferase reagent"
seqs[3]["ai"]["text"] = "Beckman Coulter Ireland Recovery media drive"
check("brand not sticky", tray(run(seqs), seqs[3]["id"]), "tray")

# 18. a label with no transcribed text named only by its model field lends its codes to nobody
seqs = [img({"photo": "tem", "kind": "other", "sn": "S1", "model": "AU480", "ref": "RRTEX24", "text": ""}), label(**alt), label(ref="RRTEX24")]
seqs[1]["ai"]["text"], seqs[2]["ai"]["text"] = "ALT OSR6107", "RRTEX24 monitor"
check("empty-text anchor", tray(run(seqs), seqs[2]["id"]), "tray")

# 19. an SN-less AI pick: label evidence of the segment wins; against a bare fresh pointer the pointer stays, flagged
seqs = [paper("a1"), label(kind="a2", lot="4410")]
r = run(seqs)
check("pointer vetoes", (r["kinds"][seqs[1]["id"]]["kind"], r["kinds"][seqs[1]["id"]]["note"][:8]), ("a1", "Kiểm tra"))
seqs = [paper("a1"), label(**alt), label(kind="a2", ref="OSR6107")]
seqs[1]["ai"]["text"] = "ALT OSR6107"
check("segment code wins", got(run(seqs), seqs[2]["id"]), "a1")

# 20. a run of AI picks is no evidence for the label between them
seqs = [label(kind="a2", lot="1"), label(kind="other", lot="4410"), label(kind="a2", lot="1")]
check("no run sandwich", tray(run(seqs), seqs[1]["id"]), "tray")

# 21. A REF-only label between two model labels identifies its own row, even on an accessory without co_tem.
DEVICE = {"model": "5C6M10", "ref": "MA-1024", "phu_kien": [
    {"key": "a1", "ten": "Alpha", "ref": "DR-92751"},
    {"key": "a2", "ten": "Beta", "model": "ZY-61573", "co_tem": True}]}
check("request references", [r.get("ref") for r in vision.labeled_rows(DEVICE)], ["MA-1024", "DR-92751", ""])
for pick in ("a1", "other"):
    seqs = [label(model="5C6M10"), label(kind=pick, ref="dr 92751", sn="SN-1011"), label(model="ZY-61573")]
    seqs[1]["ai"]["text"] = "REF DR-92751 SN SN-1011"
    r = sequence.resolve(seqs, DEVICE)
    check(f"REF between models ({pick})", [got(r, i["id"]) for i in seqs], ["main", "a1", "a2"])
    check("REF is printed evidence", got(r, seqs[1]["id"], "src"), "tem")
seqs = [label(model="MA1024"), label(model="DR-92751"), label(ref="ZY61573")]
r = sequence.resolve(seqs, DEVICE)
check("model and REF may swap fields", [got(r, i["id"]) for i in seqs], ["main", "a1", "a2"])
x = label(ref="DR92751")
check("exact beats model prefix", got(sequence.resolve([x], dict(DEVICE, model="DR92751XL")), x["id"]), "a1")

# 22. A shared reference alone cannot select a row, even with a previous label, pointer or AI pick.
shared = dict(DEVICE, phu_kien=[DEVICE["phu_kien"][0], dict(DEVICE["phu_kien"][1], ref="DR92751")])
for prev in (label(model="5C6M10"), paper("main"), label(model="ZY61573", ref="DR92751")):
    x = label(kind="a1", ref="DR-92751")
    r = sequence.resolve([prev, x], shared)
    check("shared REF needs confirmation", tray(r, x["id"]), "tray")
    check("only matching rows suggested", [s["kind"] for s in got(r, x["id"], "sugg")], ["a1", "a2"])
    check("no ambiguous facts", any(f["image"] == x["id"] for fs in r["facts"].values() for f in fs), False)
x = label(model="ZY61573", ref="DR-92751")
check("unique model resolves shared REF", got(sequence.resolve([x], shared), x["id"]), "a2")
seqs = [label(model="5C6M10", ref="DR92751", sn="SN3250"), label(model="ZY61573", ref="DR92751", sn="SN8530"),
        label(ref="DR92751", sn="SN7637"), label(ref="DR92751", sn="SN8530")]
r = sequence.resolve(seqs, dict(shared, ref="DR92751"))
check("shared main REF is not a unit ID", [got(r, i["id"]) for i in seqs], ["main", "a2", "other", "a2"])

print("\n".join(fails) or "all sequence checks pass", f"({len(fails)} fail)")
sys.exit(1 if fails else 0)
