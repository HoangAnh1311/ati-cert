"""SN must come from the same row or the same column as its serial-number marker, read from the model's own transcript."""
import asyncio, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from app import verify


def answer(sn, text, model="Patient Monitor", marker=""):
    return {"kind": "main", "photo": "tem", "sn": sn, "model": model, "ref": "", "text": text, "sn_marker": marker, "confidence": 0.9}


cases = [
    ("two columns: SN above A, LOT above B", "SN LOT\nA1234567 B7654321", [("A1234567", True), ("B7654321", False)]),
    ("two columns: REF above A, Serial No. above B", "REF Serial No.\n860392X1 US12345678", [("860392X1", False), ("US12345678", True)]),
    ("same row: LOT A ... SN B", "LOT 24A1999 SN CN7777777", [("24A1999", False), ("CN7777777", True)]),
    ("standalone SN marker on the previous line", "S/N\nCN7777777", [("CN7777777", True)]),
    ("S/NO (LG)", "S/NO. 607NTVSQD719", [("607NTVSQD719", True)]),
    ("no marker", "Patient Monitor\nEAD65185201CFR", [("EAD65185201CFR", False)]),
    ("placeholder digits", "SN: 1234567890", [("1234567890", False)]),
]


async def main():
    ok = n = 0
    for title, text, checks in cases:
        for sn, keep in checks:
            r = await verify.ground(answer(sn, text))
            good = bool(r["sn"]) == keep; ok += good; n += 1
            print(f"{'OK ' if good else 'ERR'} [{title}] {sn} -> {'keep' if r['sn'] else 'drop'}")
    r = await verify.ground(answer("A1234567", "SN LOT\nA1234567 B7654321", model=""))
    good = r["photo"] == "khong_model"; ok += good; n += 1
    print(f"{'OK ' if good else 'ERR'} [serial without a model or product code] -> {r['photo']}")
    r = await verify.ground(answer("H4TJPH4", "DELL\nService Tag (S/N): H4TJPH4", model="AC-5000"))
    good = r["sn"] == "H4TJPH4" and not r["model"]; ok += good; n += 1
    print(f"{'OK ' if good else 'ERR'} [remove inferred model but keep the label] -> {r['sn'] or 'drop'} / model={r['model']!r}")
    r = await verify.ground(answer("607NTVSQD719", "LG\nModel: 27U711B", marker="S/N"))
    good = r["sn"] == "607NTVSQD719" and r["confidence"] <= 0.55; ok += good; n += 1
    print(f"{'OK ' if good else 'ERR'} [serial omitted from transcript but S/N marker reported] -> {r['sn'] or 'drop'} conf={r['confidence']}")
    r = await verify.ground(answer("607NTVSQD719", "LG\nModel: 27U711B"))
    good = not r["sn"]; ok += good; n += 1
    print(f"{'OK ' if good else 'ERR'} [missing serial transcript and marker] -> {r['sn'] or 'drop'}")
    known = verify.known_codes({"model": "Avalon FM20", "phu_kien": [{"ref": "867246"}]})
    r = await verify.ground({**answer("DE67577888", "SN DE67577888"), "model": "", "ref": "867246"}, b"", known)
    good = r["ref"] == "867246"; ok += good; n += 1
    print(f"{'OK ' if good else 'ERR'} [request REF absent from transcript] -> ref={r['ref']!r}")
    glued = [
        ("Dell: revision A02 appended to serial", "S/N: CN-0KXMK7-WSL00-646-AJ2W\nREV A02", "CN-0KXMK7-WSL00-646-AJ2W-A02", "CN-0KXMK7-WSL00-646-AJ2W"),
        ("reject prefix following LOT", "LOT 24A19990\nREV A02", "24A19990A02", ""),
        ("reject short prefix", "S/N: CN1234\nREV A0277777", "CN1234A0277777", ""),
    ]
    for title, text, sn, want in glued:
        r = await verify.ground(answer(sn, text))
        good = r["sn"] == want; ok += good; n += 1
        print(f"{'OK ' if good else 'ERR'} [{title}] {sn} -> {r['sn'] or 'drop'}")
    print(f"{ok}/{n}")
    sys.exit(0 if ok == n else 1)
asyncio.run(main())
