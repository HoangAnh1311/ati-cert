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
        raw = raw or {}
        checked = verify.validate_codes(raw)
        tokens = {_code(s) for s in re.findall(r"[A-Za-z0-9]+(?:[./_-][A-Za-z0-9]+)*", raw.get("text") or "")}
        matches = set()
        for code in tokens | {_code(checked.get("ref"))}:
            matches.update(codes.get(code, ()))
        sns = checked.get("sn_list") or ([checked["sn"]] if checked.get("sn") else [])
        photo = raw.get("photo", "tem")
        if photo != "tem":
            sns = []
        if photo not in ("tem", "khong_sn", "khong_model"):
            checked = {}
            matches.clear()
        proof[img["id"]] = {"sn": sns, "ref": checked.get("ref") or "", "lot": checked.get("lot") or "",
                            "rows": sorted(matches)}
    return proof


def for_placement(images, proof):
    """Retain order and device cues, but don't let a rejected serial influence later photos or fusion."""
    for img in images:
        p = proof.get(img["id"])
        if not p or not img.get("ai"):
            yield img
            continue
        ai = dict(img["ai"], ref=p["ref"], lot=p["lot"], sn=next(iter(p["sn"]), ""),
                  sn_list=p["sn"] if len(p["sn"]) > 1 else [], dropped_sn="", check="")
        if len(p["rows"]) == 1 and ai.get("kind") != p["rows"][0]:
            ai.update(kind=p["rows"][0], model="")
        yield {**img, "ai": ai}


