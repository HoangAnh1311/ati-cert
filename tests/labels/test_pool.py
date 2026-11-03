"""Cert-level photo pool (app/pool.py): photos dropped for the whole certificate go to the group their printed evidence
names, continuity only fills between two photos of one group, and anything doubtful waits in the tray.
    python tests/labels/test_pool.py"""
import atexit, json, os, shutil, sys, tempfile
os.environ["GSKT_DATA_DIR"] = tempfile.mkdtemp(prefix="gskt-test-pool-")
atexit.register(shutil.rmtree, os.environ["GSKT_DATA_DIR"], True)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from app import db, pool, sequence

G1 = {"id": "g1", "stt": "1", "item": {"ten_hang": "Máy xét nghiệm nước tiểu tự động", "model": "LabUMat 2", "hang_sx": "77 Elektronika",
                                      "phu_kien": [{"key": "a1", "ten": "Máy in", "model": "LBP 6030", "co_tem": True},
                                                   {"key": "a2", "ten": "Que thử nước tiểu", "ref": "UF-10M"}]}}
G2 = {"id": "g2", "stt": "2", "item": {"ten_hang": "Máy phân tích huyết học", "model": "DxH 520", "hang_sx": "Beckman Coulter",
                                      "phu_kien": [{"key": "b1", "ten": "Máy in", "model": "LBP 6030", "co_tem": True},
                                                   {"key": "b2", "ten": "Bộ lưu điện", "model": "SRV3KI", "co_tem": True}]}}
n = 0


def photo(text="", photo="tem", sn="", model="", kind="other", path="", **more):
    global n
    n += 1
    ai = {"photo": photo, "text": text, "sn": sn, "model": model, "kind": kind, "product": "", "maker": "", **more}
    return {"id": f"p{n}", "filename": f"IMG_{7000 + n}.JPG", "status": "done", "created_at": n, "pool_seq": n,
            "pool_path": path, "ai": ai, "group_id": ""}


def blank(**kw):
    return photo(photo="khong_sn", **kw)


fails = []


def check(name, got, want):
    if got != want:
        fails.append(f"{name}: {got!r} != {want!r}")


def run(photos, groups=(G1, G2), **kw):
    return pool.assign(photos, list(groups), **kw)


lab = lambda: photo("LabUMat 2\nSN 230145", sn="230145", model="LabUMat 2")
dxh = lambda: photo("DxH 520\nSN BC51234", sn="BC51234", model="DxH 520")

# 1. a printed model listed by exactly one group places the photo, with the evidence
p = [lab(), dxh()]
r = run(p)
check("code g1", (r[p[0]["id"]]["group"], r[p[0]["id"]]["src"]), ("g1", "code"))
check("code g2", (r[p[1]["id"]]["group"], r[p[1]["id"]]["src"]), ("g2", "code"))
check("evidence note", "LABUMAT2" in r[p[0]["id"]]["via"].upper().replace(" ", ""), True)

# 2. a code both groups list (the same printer) tells nothing: tray
p = [photo("Canon LBP 6030\nSN XQP12345", sn="XQP12345", model="LBP 6030")]
check("shared code -> tray", run(p)[p[0]["id"]]["group"], "")

# 3. a photo without evidence between two photos of one group joins it, marked low confidence
p = [lab(), blank(), lab()]
r = run(p)
check("sandwich", (r[p[1]["id"]]["group"], r[p[1]["id"]]["src"], r[p[1]["id"]]["low"]), ("g1", "seq", True))
check("sandwich note", "thiết bị 01" in r[p[1]["id"]]["via"], True)

# 4. where two groups' photos meet, the photos in between stay in the tray, with both neighbours suggested
p = [lab(), blank(), dxh()]
r = run(p)
check("boundary -> tray", r[p[1]["id"]]["group"], "")
check("boundary suggestions", sorted(s["group"] for s in r[p[1]["id"]]["sugg"]), ["g1", "g2"])

# 5. a contradiction stops the run: another group's code in the middle, and an unknown code, both break continuity
p = [lab(), blank(), dxh(), blank(), lab()]
r = run(p)
check("contradiction", [r[i["id"]]["group"] for i in p], ["g1", "", "g2", "", "g1"])
p = [lab(), photo("Made in Germany\nREF 9X812345"), lab()]
check("foreign label -> tray", run(p)[p[1]["id"]]["group"], "")

# 5b. a lone code of g2 inside a stretch of g1 photos (two anchors each side) is a suspected misread: tray, g1 suggested
# first, and g1's run goes on across it; two g2 photos in a row are a real visit to g2 and stay
p = [lab(), lab(), blank(), dxh(), blank(), lab(), lab()]
r = run(p)
check("island -> tray", r[p[3]["id"]]["group"], "")
check("island suggests the surrounding group first", [s["group"] for s in r[p[3]["id"]]["sugg"]][:2], ["g1", "g2"])
check("run continues across the island", (r[p[2]["id"]]["group"], r[p[4]["id"]]["group"]), ("g1", "g1"))
p = [lab(), lab(), dxh(), dxh(), lab(), lab()]
r = run(p)
check("two in a row -> real visit", [r[i["id"]]["group"] for i in p[2:4]], ["g2", "g2"])

# 6. the AI's row pick (it saw every group's rows) is no evidence on its own, only a suggestion
p = [blank(kind="g2/main")]
r = run(p)
check("AI pick not evidence", r[p[0]["id"]]["group"], "")
check("AI pick suggested", [s["group"] for s in r[p[0]["id"]]["sugg"]][:1], ["g2"])

# 7. one group: everything goes there
p = [blank(), photo("whatever 123456")]
check("single group", {r["src"] for r in run(p, groups=(G1,)).values()}, {"only"})

# 8. the user's choice is kept, also against the evidence; SKIP keeps it out of every group
p = [lab(), lab()]
r = run(p, fixed={p[0]["id"]: "g2", p[1]["id"]: pool.SKIP})
check("user fixed", (r[p[0]["id"]]["group"], r[p[0]["id"]]["src"]), ("g2", "user"))
check("user skip", r[p[1]["id"]]["group"], pool.SKIP)

# 9. a request-sheet photo naming an STT places the sheet
p = [photo("STT 2 Máy phân tích huyết học", photo="giay_to", kind="none", pointer_stt="2")]
check("sheet stt", run(p)[p[0]["id"]]["src"], "sheet")

# 10. distinctive words of one group place a photo; words both groups list do not
p = [photo("Beckman Coulter Inc.\nMiami FL")]
check("words", run(p)[p[0]["id"]]["group"], "g2")
both = [dict(G1, item={**G1["item"], "hang_sx": "Beckman Coulter"}), G2]
check("shared words ignored", run(p, groups=both)[p[0]["id"]]["group"], "")

# 11. a subfolder named after a group is a hint for the photos in it without other evidence
p = [blank(path="02 DxH 520/IMG_1.JPG"), blank(path="02 DxH 520/IMG_2.JPG")]
r = run(p)
check("folder hint", {r[i["id"]]["group"] for i in p}, {"g2"})
p = [lab(), blank(path="x/IMG_1.JPG"), lab()]
p[0]["pool_path"] = p[2]["pool_path"] = "x/IMG_0.JPG"
r = run(p)
check("same folder sandwich", r[p[1]["id"]]["group"], "g1")
p[1]["pool_path"] = "y/IMG_1.JPG"
check("other folder no sandwich", run(p)[p[1]["id"]]["group"], "")

# 12. photos already in a group vouch for its codes: a pool photo showing one of them follows
placed = [{**photo("Pump ZZ9-88123\nSN 778899", sn="778899", model="ZZ9-88123"), "group_id": "g2"}]
p = [photo("Pump ZZ9-88123\nSN 778900", sn="778900", model="ZZ9-88123")]
check("learned from placed", run(p, placed=placed)[p[0]["id"]]["group"], "g2")

# 13. merged prompt rows: every group's rows under "<group>/<key>"
rows = pool.prompt_rows([G1, G2])
check("prompt rows", sorted(r["key"] for r in rows)[:3], ["g1/a1", "g1/a2", "g1/main"])
check("prompt rows cap", len(pool.prompt_rows([{"id": f"x{i}", "item": G2["item"]} for i in range(40)])) <= pool.MAX_ROWS, True)

# 14. database glue: the API shows a pool photo in its assigned group with its AI pick remapped; the tray is counted
db.execute("INSERT INTO certificates(id, data, status, created_at, updated_at) VALUES('c1', ?, 'draft', 1, 1)",
           (json.dumps({"groups": [G1, G2], "chips": {}}),))


def put(iid, ai, seq):
    db.execute("""INSERT INTO images(id, cert_id, group_id, unit, sha256, filename, key_thumb, status, ai, created_at, pool_group, pool_seq)
                  VALUES(?, 'c1', '', -1, ?, ?, 'k', 'done', ?, ?, '', ?)""", (iid, iid * 8, f"IMG_{seq}.JPG", json.dumps(ai), seq, seq))


put("d1", {**lab()["ai"], "kind": "g1/main"}, 1)
put("d2", blank()["ai"], 2)
put("d3", {**lab()["ai"], "kind": "g1/main"}, 3)
put("d4", {**dxh()["ai"], "kind": "g1/main"}, 4)
put("d5", blank()["ai"], 5)
pool.refresh("c1")
view = {r["id"]: db.image_to_dict(r) for r in db.query("SELECT * FROM images WHERE cert_id='c1'")}
check("db group", [view[i]["group_id"] for i in ("d1", "d2", "d3", "d4", "d5")], ["g1", "g1", "g1", "g2", ""])
check("db kind remapped", (view["d1"]["ai"]["kind"], view["d4"]["ai"]["kind"]), ("main", "other"))
check("db pool view", (view["d2"]["pool"]["src"], view["d2"]["pool"]["low"]), ("seq", True))
check("tray count", pool.tray_count("c1"), 1)
check("export warning", pool.warn("c1", {"general": []})["general"][0][:7], "Còn 1 ả")
pool.set_user("c1", ["d5"], "g2")
check("set user", db.image_to_dict(db.query_one("SELECT * FROM images WHERE id='d5'"))["group_id"], "g2")
check("no warning", pool.warn("c1", {"general": []})["general"], [])
pool.set_user("c1", ["d5"], None)
check("back to auto", db.image_to_dict(db.query_one("SELECT * FROM images WHERE id='d5'"))["group_id"], "")
# a group removed from the cert: its photos fall back to the tray
db.execute("UPDATE certificates SET data=?, updated_at=2 WHERE id='c1'", (json.dumps({"groups": [G2], "chips": {}}),))
pool.refresh("c1")
check("group removed", db.image_to_dict(db.query_one("SELECT * FROM images WHERE id='d1'"))["group_id"], "g2")
db.execute("UPDATE certificates SET data=?, updated_at=3 WHERE id='c1'", (json.dumps({"groups": [G1, G2], "chips": {}}),))
pool.refresh("c1")
# a chip the reviewer confirmed keeps its photos where they are, whatever the evidence says later
data = {"groups": [{**G1, "cells": {"main": [["k1"]]}}, G2], "chips": {"k1": {"src": "ai", "userConfirmed": True, "images": ["d2"]}}}
db.execute("UPDATE certificates SET data=?, updated_at=4 WHERE id='c1'", (json.dumps(data),))
db.execute("DELETE FROM images WHERE id IN ('d1', 'd3')")
pool.refresh("c1")
check("locked by chip", db.image_to_dict(db.query_one("SELECT * FROM images WHERE id='d2'"))["group_id"], "g1")
# a photo placed directly in a group is untouched
db.execute("""INSERT INTO images(id, cert_id, group_id, unit, sha256, filename, key_thumb, status, ai, created_at)
              VALUES('e1', 'c1', 'g2', 0, 'e1e1', 'IMG_9.JPG', 'k', 'done', ?, 9)""", (json.dumps(lab()["ai"]),))
pool.refresh("c1")
e1 = db.image_to_dict(db.query_one("SELECT * FROM images WHERE id='e1'"))
check("group photo untouched", (e1["group_id"], "pool" in e1, e1["ai"]["kind"]), ("g2", False, "other"))

# 15. When EXIF is incomplete, a slow upload must not move a label past the next sheet in the group view.
p = [photo(photo="giay_to", pointer="g1/a1"), blank(ref="AB1234"), photo(photo="giay_to", pointer="g1/a2")]
p[0].update(taken_src="exif", taken_at=10)
p[1]["created_at"], p[2]["created_at"] = p[2]["created_at"], p[1]["created_at"]
for i, name in zip(p, ("before.jpg", "label.jpg", "after.jpg")):
    i.update(filename=name, pool_group="g1")


def group_view(photos):
    out = []
    for i in photos:
        group, ai, info = pool.effective(i, i["ai"])
        out.append({k: v for k, v in dict(i, group_id=group, ai=ai, pool=info).items() if not k.startswith("pool_")})
    return out


view = group_view(p)
check("partial EXIF respects pool order", [i["id"] for i in sequence.order(view)], [i["id"] for i in pool.order(p)])
check("label follows correct sheet", sequence.resolve(view, G1["item"])["kinds"][p[1]["id"]]["kind"], "a1")
for i, path in zip(p, ("x/IMG_003.JPG", "y/IMG_004.JPG", "y/IMG_001.JPG")):
    i.update(filename=path.split("/")[-1], pool_path=path)
view = group_view(p)
check("camera counters across folders", [i["id"] for i in sequence.order(view)], [i["id"] for i in pool.order(p)])
check("pointer stops at folder boundary", sequence.resolve(view, G1["item"])["kinds"][p[1]["id"]]["kind"], "other")

print("\n".join(fails) or "all pool checks pass", f"({len(fails)} fail)")
sys.exit(1 if fails else 0)
