"""Replay recorded raw AI answers (llm/*.json, captured from the real model, including its mistakes such as folding
six devices into one group) through the code-side grounding, without the AI or a server, and score them like evalimport."""
import json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
from app import request_import as ri
from score import score

expect = json.load(open(os.path.join(HERE, "expect.json")))
only = sys.argv[1] if len(sys.argv) > 1 else ""
ok = total = 0
for name, exp in expect.items():
    raw_path = os.path.join(HERE, "llm", os.path.splitext(name)[0] + ".json")
    if (only and only not in name) or not os.path.exists(raw_path):
        continue
    lines = ri.docx_lines(open(os.path.join(HERE, name), "rb").read())
    out = ri._clean(json.load(open(raw_path)), lines)
    groups = []
    for g in out["danh_muc"]:
        item = ri.to_item(g)
        for acc in item["phu_kien"]:
            acc.pop("_doc", None)
        groups.append({"stt": g.get("stt", ""), "units": max(1, g.get("so_luong") or 1), "item": item})
    checks, fails = score(exp, groups, out["canh_bao"])
    ok += checks - len(fails)
    total += checks
    print(f"{'OK ' if not fails else 'ERR'} {name}: {checks - len(fails)}/{checks}" + "".join(f"\n      - {f}" for f in fails))
print(f"{ok}/{total}")
sys.exit(0 if ok == total else 1)
