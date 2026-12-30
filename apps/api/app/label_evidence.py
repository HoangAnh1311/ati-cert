"""Read-only checks for old and new OCR results, before placement and before printing."""
import re
from collections import defaultdict

from . import db, verify, vision


def _code(value):
    return re.sub("[^A-Z0-9]", "", (value or "").upper())


def _index(item):
    # Exact printed model/REF can veto a different row, even if that row has the same serial.
    codes = defaultdict(set)
    parts = {"main": item, **{a.get("key") or f"a{i}": a for i, a in enumerate(item.get("phu_kien") or [], 1)}}
    for row in vision.labeled_rows(item):
        for field in ("model", "ref", "ky_ma_hieu"):
            for value in re.split(r"[;,\n]|\s+/\s+", parts.get(row["key"], {}).get(field) or ""):
                code = _code(value)
                if len(code) >= 4 and any(c.isdigit() for c in code) and (not code.isdigit() or len(code) >= 6):
                    codes[code].add(row["key"])
    return codes


def inspect_photos(item, images):
    """Do not send OCR text to the lite client. Keep only verified codes and possible source rows."""
    codes = _index(item)
    proof = {}
    for img in images:
        raw = img.get("ai")
        if img.get("status") != "done":
            continue
        raw = verify.stored_photo(raw) or {}
        checked = verify.validate_codes(raw)
        tokens = {_code(s) for s in re.findall(r"[A-Za-z0-9]+(?:[./_-][A-Za-z0-9]+)*", raw.get("text") or "")}
        matches = set()
        for code in tokens | {_code(checked.get("ref"))}:
            matches.update(codes.get(code, ()))
        sns = checked.get("sn_list") or ([checked["sn"]] if checked.get("sn") else [])
        photo = raw.get("photo", "tem")
        if photo not in ("tem", "khong_model"):
            sns = []
        if photo not in ("tem", "khong_sn", "khong_model"):
            checked = {}
            matches.clear()
        proof[img["id"]] = {"sn": sns, "ref": checked.get("ref") or "", "lot": checked.get("lot") or "",
                            "rows": sorted(matches)}
        model = _code(raw.get("model"))
        direct = codes.get(_code(checked.get("ref")), set()) | (codes.get(model, set()) if model in tokens else set())
        if len(matches) == 1 and matches == direct:
            proof[img["id"]]["exact"] = next(iter(matches))
        if not checked:
            proof[img["id"]]["excluded"] = True
    return proof


def for_placement(images, proof):
    """Retain order and device cues, but don't let a rejected serial influence later photos or fusion."""
    for img in images:
        p = proof.get(img["id"])
        if not p or not img.get("ai"):
            yield img
            continue
        ai = dict(verify.stored_photo(img["ai"]), ref=p["ref"], lot=p["lot"], sn=next(iter(p["sn"]), ""),
                  sn_list=p["sn"] if len(p["sn"]) > 1 else [], dropped_sn="", check="")
        if len(p["rows"]) == 1 and ai.get("kind") != p["rows"][0]:
            ai.update(kind=p["rows"][0], model="")
        yield {**img, "ai": ai, "verified_codes": True, "exact_row": p.get("exact")}


def _fits(proof, row):
    return not proof["rows"] or row in proof["rows"]


def _verified(label, sources):
    checked = {}
    for key in ("sn", "ref", "lot"):
        value = label.get(key)
        if not value:
            continue
        candidates = [v for p in sources for v in (p[key] if key == "sn" else [p[key]])]
        checked[key] = value if _code(value) and any(_code(value) == _code(v) for v in candidates) else ""
    if checked.get("ref"):
        checked["printed_ref"] = True
    return checked


def check_output(cert_id, data):
    """Recompute proof from this certificate's photos, never from a client assertion. Only edit the export copy."""
    chips = data.get("chips") or {}
    groups = data.get("groups") or []
    for c in chips.values():
        c.pop("_observations", None)
        c.pop("_linked_sn", None)
    if not any(g.get("facts") for g in groups) and not any(c.get("images") or c.get("src") == "ai" or "codeProof" in c for c in chips.values()):
        return
    photos = defaultdict(list)
    for r in db.query("SELECT * FROM images WHERE cert_id=? AND status='done' AND purged=0", (cert_id,)):
        img = db.image_to_dict(r)
        photos[img["group_id"]].append(img)
    for group in groups:
        proof = inspect_photos(group.get("item") or {}, photos[group["id"]])
        for row, cols in (group.get("cells") or {}).items():
            for col in cols:
                for cid in col:
                    c = chips.get(cid)
                    if not c or c.get("src") == "manual" or c.get("userConfirmed"):
                        continue
                    if not (c.get("images") or c.get("src") == "ai" or c.get("codeProof")):
                        continue
                    sources = [proof[k] for k in c.get("images") or [] if k in proof and
                               (c.get("userMoved") or _fits(proof[k], row))]
                    if sources and all(p.get("excluded") for p in sources) and not c.get("userMoved"):
                        for key in ("sn", "ref", "lot", "model", "year", "maker", "country"):
                            original = c.get("ai0") or {}
                            if key not in original or original[key] == c.get(key):
                                c[key] = ""
                    c["codeProof"] = _verified(c, sources)
                    # A shared serial is one unit, not evidence that every photo carries the first LOT.
                    serial = _code(c.get("sn"))
                    linked = [p for p in sources if serial and any(_code(v) == serial for v in p["sn"])]
                    if len(linked) > 1:
                        c["_observations"] = [{"ref": p["ref"], "lot": p["lot"]} for p in linked]
                    # The old merge filled empty fields without updating ai0. That isn't a manual edit.
                    original = c.get("ai0") or {}
                    for key in ("lot", "ref"):
                        if key in original and not original[key] and c.get(key):
                            original[key] = c[key]
        for row, facts in (group.get("facts") or {}).items():
            kept = []
            for fact in facts:
                p = proof.get(fact.get("image"))
                if not p or p.get("excluded") or not _fits(p, row) or (data.get("userSkip") or {}).get(fact["image"]):
                    continue
                fact["codeProof"] = _verified(fact, [p])
                kept.append(fact)
            group["facts"][row] = kept
