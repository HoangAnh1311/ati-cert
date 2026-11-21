"""Fusing repeated shots of one label (app/fuse.py): look-alike reads of one label join, sibling units with close serials
never do, look-alike characters follow the document / the row's other serials / confirmed shapes, and what no constraint
settles is flagged (with a re-read request) instead of guessed.
    python tests/labels/test_fuse.py"""
import os, sys, tempfile
os.environ["GSKT_DATA_DIR"] = tempfile.mkdtemp(prefix="gskt-fuse-")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from app import fuse

ITEM = {"ten_hang": "Máy soi cổ tử cung", "model": "AC-5000", "sn_doc": [], "phu_kien": [
    {"key": "a5", "ten": "Màn hình", "model": "27U711B-B", "co_tem": True, "sn_doc": []}]}
n = 0
fails = []


def img(sn="", conf=0.95, check="", kind="main", model="AC-5000", sn_list=None, dropped="", maker="Alltion"):
    global n
    n += 1
    ai = {"photo": "tem" if sn else "khong_sn", "kind": kind if sn else "none", "kind_ai": kind, "sn": sn, "sn_list": sn_list or [],
          "model": model, "maker": maker, "confidence": conf, "check": check}
    if dropped:
        ai["dropped_sn"] = dropped
    return {"id": f"i{n}", "filename": f"IMG_{7000 + n}.JPG", "status": "done", "created_at": n, "ai": ai}


def check(name, got, want):
    if got != want:
        fails.append(f"{name}: {got!r} != {want!r}")


def fused(imgs, item=ITEM, learned=None, units=0):
    out = fuse.resolve(imgs, item, {}, learned, units)
    return [(out.get(i["id"]) or {}).get("sn", [i["ai"]["sn"]] if i["ai"]["sn"] else [None])[0] for i in imgs]


BLUR = "AI đọc SN nhưng không chép dòng SN trong chữ trên tem – kiểm tra ảnh"


def flags(imgs, item=ITEM, units=0):
    out = fuse.resolve(imgs, item, {}, None, units)
    return [((out.get(i["id"]) or {}).get("flag") or [""])[0] for i in imgs]

# 1. a blurry O read joins the two clear shots of the same label
x = [img("COE260071"), img("COE26OO71", 0.55, BLUR), img("COE260071")]
check("0/O vote", fused(x), ["COE260071"] * 3)
check("note", "Gộp 3 ảnh" in fuse.resolve(x, ITEM)[x[1]["id"]]["note"], True)

# 2. sibling units one digit apart never merge, even when one shot is weak
x = [img("COE260071"), img("COE260072", 0.55, BLUR), img("COE260073"), img("COE260074")]
check("siblings kept", fused(x), ["COE260071", "COE260072", "COE260073", "COE260074"])
x = [img("K12345671"), img("K12345677", 0.55, BLUR)]
check("near slip without document kept", fused(x), ["K12345671", "K12345677"])

# 3. a single shot's O inside the row's fixed digits follows the sibling serials
x = [img("COE260071"), img("COE260072"), img("COE26OO73")]
check("sibling fixed chars", fused(x), ["COE260071", "COE260072", "COE260073"])
check("sibling fix not flagged", fuse.resolve(x, ITEM)[x[2]["id"]].get("flag"), None)
check("sibling fix noted", "SN sửa O→0" in fuse.resolve(x, ITEM)[x[2]["id"]]["note"], True)
x = [img("607NTYTQD698", kind="a5", model="27U711B-B"), img("607NTABQD808", kind="a5", model="27U711B-B"),
     img("607NTVSOD719", kind="a5", model="27U711B-B")]
check("Q/O from siblings", fused(x)[2], "607NTVSQD719")

# 4. alphanumeric tags keep their letters: a digit where siblings happen to have letters is not changed
x = [img("Q3TJPH4"), img("12TJPH4"), img("12TJPH4"), img("P3TJPH4"), img("SJTJPH4"), img("JCTJPH4")]
check("dell tags", fused(x), ["Q3TJPH4", "12TJPH4", "12TJPH4", "P3TJPH4", "SJTJPH4", "JCTJPH4"])
x = [img("G2TJPH4"), img("F1TJPH4"), img("H4TJPH4"), img("90TJPH4")]
check("dell tags 2", fused(x), ["G2TJPH4", "F1TJPH4", "H4TJPH4", "90TJPH4"])

# 5. the request document's serial wins on look-alikes; a weak near slip joins a serial the document lists
doc = {**ITEM, "sn_doc": ["COE260071", "COE260072"]}
x = [img("C0E26OO71")]
check("doc snap", fused(x, doc), ["COE260071"])
check("doc snap not flagged", fuse.resolve(x, doc)[x[0]["id"]].get("flag"), None)
x = [img("COE260071"), img("COE260077", 0.55, BLUR)]
check("near slip with document", fused(x, doc), ["COE260071", "COE260071"])
x = [img("COE260072"), img("COE260073", 0.55, BLUR)]
check("digits one apart never slip", fused(x, doc), ["COE260072", "COE260073"])
x = [img("COE260071"), img("COE260072", 0.55, BLUR)]
check("document lists both", fused(x, doc), ["COE260071", "COE260072"])

# 6. GS1 "(21)" glued in front of the serial
x = [img("21PIRLN21001791", kind="other", model=""), img("PIRLN21001791", kind="other", model="")]
check("gs1 glue", fused(x), ["PIRLN21001791"] * 2)

# 7. different rows / models with look-alike serials stay apart
x = [img("AB12345O"), img("AB123450", kind="a5", model="27U711B-B")]
check("other row kept", fused(x), ["AB12345O", "AB123450"])

# 8. an SN-less shot whose dropped number is a look-alike / slip of a label shot next to it is attached to that label
x = [img("COE260071"), img(dropped="COE26OO71"), img(dropped="COE26071")]
out = fuse.resolve(x, ITEM, {})
check("attach look-alike", out.get(x[1]["id"], {}).get("attach"), "COE260071")
check("attach slip", out.get(x[2]["id"], {}).get("attach"), "COE260071")
x = [img(dropped="COE26OO71"), img(dropped="COE26OO71")]
check("no label to attach to", fuse.resolve(x, ITEM, {}), {})

# 9. what no constraint settles is flagged, not guessed; a focused re-read that agrees settles shots that disagree, never a
# font doubt (the model repeats its misread)
x = [img("OB001I1L")]
check("letter between digits", "dễ nhầm" in flags(x)[0], True)
check("no re-read for font doubts", fuse.resolve(x, ITEM, {})[x[0]["id"]].get("reread"), None)
x[0]["ai"]["reread"] = {"sn": "OB001I1L", "where": "device"}
check("agreeing re-read keeps font doubt", "dễ nhầm" in flags(x)[0], True)
x = [img("9OTJPH4"), img("90TJPH4")]
check("even split flagged", ["dễ nhầm" in f for f in flags(x)], [True, True])
check("re-read asked", fuse.resolve(x, ITEM, {})[x[1]["id"]]["reread"]["sn"], "90TJPH4")
x[1]["ai"]["reread"] = {"sn": "90TJPH4", "where": "device"}
check("re-read settles split", flags(x), ["", ""])
check("asked once", fuse.resolve(x, ITEM, {}).get(x[1]["id"], {}).get("reread"), None)
x[1]["ai"]["reread"] = {"sn": "9OTJPH4", "where": "device"}
check("re-read differs", "AI đọc lại ra 9OTJPH4" in flags(x)[1], True)
check("re-read does not vote", fused(x), ["90TJPH4", "90TJPH4"])
x[1]["ai"]["reread"] = {"sn": "90TJPH4", "where": "packaging"}
check("re-read packaging", "bao bì" in flags(x)[1], True)
check("plain serials not flagged", flags([img("COE260071"), img("8CG1234XYZ"), img("S0K3M3100015"), img("CN-0KXMK7-WSL00-646-AJ2W")]), [""] * 4)
x = [img("90TJPH4"), img("90TJPH4"), img("9OTJPH4", 0.55, BLUR)]
check("weak dissent is noise", flags(x), [""] * 3)
x = [img("COE260071"), img("C0E260072")]
check("one sibling disagrees", "dễ nhầm" in flags(x)[1], True)
check("serial = request model", "trùng model" in flags([img("AC-5000")])[0], True)
x = [img("COE260071"), img("COE260072"), img("COE20073")]
check("length misfit", "khác dạng" in flags(x)[2], True)
x = [img("COE260071"), img("COE260072"), img("COE260073"), img("COE760074")]
check("prefix misfit", "khác dạng" in flags(x)[3], True)
check("next serials fit", flags([img("COE260071"), img("COE260072"), img("COE260079")]), [""] * 3)

# 9b. a row with more serials than the request's quantity flags its outliers
x = [img("COE260071"), img("COE260072"), img("111300", 0.9)]
check("quantity outlier", [bool(f) for f in flags(x, units=2)], [False, False, True])
x = [img("COE260071"), img("COE260072"), img("COE260079", 0.9)]
check("quantity extra", ["nhiều SN hơn" in f for f in flags(x, units=2)], [False, False, True])
check("quantity ok", flags(x, units=3), [""] * 3)
check("quantity unknown", flags(x), [""] * 3)
x = [img("COE260071"), img("COE260072"), img("COE260073", 0.55, BLUR)]
check("quantity weakest", [bool(f) for f in flags(x, units=2)], [False, False, True])

# 10. learned shapes: a lone label of a maker whose confirmed serials are all digits there
learned = {"m:AC5000": {"AAA999999": 6}}
x = [img("COE26OO71")]
check("learned shapes", fused(x, ITEM, learned), ["COE260071"])
check("too few learned", fused([img("COE26OO71")], ITEM, {"m:AC5000": {"AAA999999": 2}}), ["COE26OO71"])
check("letters need more", fused([img("COE2600I1")], ITEM, {"m:AC5000": {"AAA999999": 6}}), ["COE260011"])

# 11. sn_list labels: each serial fuses on its own
x = [img("21A0011", sn_list=["21A0011", "21A0012"]), img("21AOO11")]
check("sn_list", fuse.resolve(x, ITEM, {}).get(x[1]["id"], {}).get("sn"), ["21A0011"])

# 12. learning: shapes and look-alike fixes of reviewed chips, never whole serials
data = {"groups": [{"cells": {"main": [["c1", "c2"], ["c3"]]}}], "chips": {
    "c1": {"sn": "COE260071", "model": "AC-5000", "maker": "Alltion", "ai0": {"sn": "COE26OO71"}},
    "c2": {"sn": "COE260072", "model": "AC-5000", "ai0": {"sn": "COE260072"}},
    "c3": {"sn": "COE260073", "model": "AC-5000", "src": "manual", "userConfirmed": True}}}
stats = fuse.cert_stats(data, exported=False)
check("shapes", stats["shapes"], {"m:AC5000": {"AAA999999": 2}, "k:ALLTION": {"AAA999999": 1}})
check("fix log", stats["fixes"], [{"key": "m:AC5000", "ai": "AAA99AA99", "user": "AAA999999", "subs": [[5, "O", "0"], [6, "O", "0"]], "look": True}])
check("no serials stored", "COE26" in str(stats), False)
check("exported counts all", fuse.cert_stats(data, exported=True)["shapes"]["m:AC5000"], {"AAA999999": 3})
fuse.learn("cert1", data)
fuse.learn("cert2", data, exported=True)
check("patterns", fuse.patterns()["m:AC5000"], {"AAA999999": 5})
check("fix summary", fuse.fix_summary(), [("O→0", 4)])
fuse.forget("cert2")
check("forget", fuse.patterns()["m:AC5000"], {"AAA999999": 2})

print("\n".join(fails) or "all fuse checks pass", f"({len(fails)} fail)")
sys.exit(1 if fails else 0)
