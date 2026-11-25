"""Score one import result (API "groups" shape) against an expect.json entry. Shared by evalimport.py and test_replay.py.

Group keys: units, model (matched against model + name), optional stt, fields {model, hang_sx, nuoc_sx, don_vi} compared exactly
(after normalising case and punctuation). Accessories: [name, per-unit qty, nested, optional {don_vi, co_tem, model, hang, nuoc}].
"absent" names must not appear anywhere; "warn" substrings must appear in the warnings."""
import re
import unicodedata

norm = lambda t: re.sub(r"[^0-9a-zà-ỹđ]", "", unicodedata.normalize("NFC", str(t or "")).lower())


def score(exp: dict, groups: list, warnings: list) -> tuple[int, list]:
    fails, checks = [], 1
    if len(groups) != len(exp["groups"]):
        fails.append(f"{len(groups)} groups, expected {len(exp['groups'])}: {[g['item']['ten_hang'] for g in groups]}")
    taken = set()
    for eg in exp["groups"]:
        g = next((g for i, g in enumerate(groups) if i not in taken and norm(eg["model"]) in norm(g["item"]["model"] + g["item"]["ten_hang"])
                  and ("stt" not in eg or str(g["stt"]) == eg["stt"])), None)
        g = g or next((g for i, g in enumerate(groups) if i not in taken and norm(eg["model"]) in norm(g["item"]["model"] + g["item"]["ten_hang"])), None)
        checks += 1
        if not g:
            fails.append(f"missing group {eg['model']}")
            continue
        taken.add(groups.index(g))
        checks += 1
        if g["units"] != eg["units"]:
            fails.append(f"{eg['model']}: quantity {g['units']}, expected {eg['units']}")
        if "stt" in eg:
            checks += 1
            if str(g["stt"]) != eg["stt"]:
                fails.append(f"{eg['model']}: STT '{g['stt']}', expected {eg['stt']}")
        for key, want in eg.get("fields", {}).items():
            checks += 1
            if norm(g["item"].get(key)) != norm(want):
                fails.append(f"{eg['model']}: {key} “{g['item'].get(key)}”, expected “{want}”")
        accs = g["item"]["phu_kien"]
        used = set()
        for ename, eqty, enested, *extra in eg["acc"]:
            extra = extra[0] if extra else {}
            checks += 3 + len(extra)
            a = next((a for i, a in enumerate(accs) if i not in used and norm(ename) in norm(a["ten"])), None)
            if not a:
                fails.append(f"missing “{ename}”")
                continue
            used.add(accs.index(a))
            if a["sl_moi_may"] != eqty:
                fails.append(f"“{ename}” quantity {a['sl_moi_may']}, expected {eqty} ({a.get('cong_thuc')})")
            if a["ten"].startswith(("- ", "+ ")) != enested:
                fails.append(f"“{ename}” {'should not' if not enested else 'must'} be a child item")
            for key, want in extra.items():
                got = a.get(key)
                if (got != want) if isinstance(want, bool) else (norm(got) != norm(want)):
                    fails.append(f"“{ename}” {key} “{got}”, expected “{want}”")
        extra = [a["ten"] for i, a in enumerate(accs) if i not in used]
        checks += 1
        if extra:
            fails.append(f"unexpected: {extra}")
    for bad in exp["absent"]:
        checks += 1
        if any(norm(bad) in norm(a["ten"] + g["item"]["ten_hang"]) for g in groups for a in g["item"]["phu_kien"]):
            fails.append(f"unexpected item “{bad}” from the specification section")
    for want in exp.get("warn", []):
        checks += 1
        if not any(want in w for w in warnings):
            fails.append(f"missing warning “{want}”")
    return checks, fails
