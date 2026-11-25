"""Offline check of the code-side grounding: feed a deliberately poor AI answer (names only, wrong quantities,
no parent links, group headers missing, no maker/country) and verify everything is rebuilt from the document."""
import json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
from app import request_import as ri

expect = json.load(open(os.path.join(HERE, "expect.json")))
only = sys.argv[1] if len(sys.argv) > 1 else ""
ok = total = 0
for name, exp in expect.items():
    path = os.path.join(HERE, name)
    if (only and only not in name) or not os.path.exists(path):
        continue
    lines = ri.docx_lines(open(path, "rb").read())
    groups = []
    for eg in exp["groups"]:
        acc = eg["acc"]
        headers = {a[0] for a, b in zip(acc, acc[1:]) if not a[2] and b[2]}
        accs = [{"ten": a[0], "ghi_chu": "", "sl": 1, "thuoc": "", "dong": 0, "don_vi": "cái", "co_tem": False,
                 "model": "", "hang": "", "nuoc": "", "ky_ma_hieu": ""} for a in acc if a[0] not in headers]
        groups.append({"stt": "", "ten_hang": eg["model"], "model": eg["model"], "so_luong": 0, "don_vi": "", "hang_sx": "", "nuoc_sx": "", "phu_kien": accs})
    out = ri._clean({"danh_muc": groups}, lines)
    total += 1
    if len(out["danh_muc"]) != len(exp["groups"]):
        print(f"ERR {name}: {len(out['danh_muc'])} groups, expected {len(exp['groups'])}")
    else:
        ok += 1
    for eg, g in zip(exp["groups"], out["danh_muc"]):
        item = ri.to_item(g)
        checks = [("units", g["so_luong"], eg["units"])] + ([("stt", g["stt"], eg["stt"])] if "stt" in eg else [])
        checks += [(k, item[k], v) for k, v in eg.get("fields", {}).items() if k not in exp.get("llm_fields", [])]
        for what, got, want in checks:
            total += 1
            good = ri._norm_key(str(got)) == ri._norm_key(str(want))
            ok += good
            if not good:
                print(f"ERR {name} {eg['model']}: {what} {got!r}, expected {want!r}")
        got = {ri._norm_key(a["ten"].lstrip("-+ ")): a for a in item["phu_kien"]}
        for n, qty, nested, *extra in eg["acc"]:
            total += 1
            a = next((v for k, v in got.items() if ri._norm_key(n) in k), None)
            good = a is not None and a["sl_moi_may"] == qty and a["ten"].startswith(("- ", "+ ")) == nested
            for k, v in (extra[0] if extra else {}).items():
                good = good and ri._norm_key(str(a.get(k) or a.get("_doc", {}).get(k, ""))) == ri._norm_key(str(v))
            ok += good
            if not good:
                print(f"ERR {name}: {n} -> {a and {k: a.get(k) for k in ('ten', 'sl_moi_may', 'cong_thuc', 'don_vi', 'co_tem', 'model', 'hang', 'nuoc')}} (expected {qty}, nested={nested}, {extra})")
        extra = [a["ten"] for a in item["phu_kien"] if not any(ri._norm_key(e[0]) in ri._norm_key(a["ten"]) for e in eg["acc"])]
        total += 1
        ok += not extra
        if extra:
            print(f"ERR {name}: unexpected {extra}")
    if out["canh_bao"]:
        print(f"   {name} warnings: {out['canh_bao']}")
print(f"{ok}/{total}")
sys.exit(0 if ok == total else 1)
