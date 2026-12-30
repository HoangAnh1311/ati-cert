"""Build bounded, de-identified evidence for the paired terminal worker."""
import json
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from contextlib import closing


from . import verify
from .sequence import FACT_FIELDS, ordered_with_source


def codes(part):
    for field in ("model", "ref", "ky_ma_hieu"):
        for raw in re.split(r"[;,\n]+", part.get(field) or ""):
            value = re.sub("[^A-Z0-9]", "", raw.upper())
            if len(value) >= 4 and any(c.isdigit() for c in value):
                yield value


def _has_metadata(label, fields=FACT_FIELDS):
    return any(str(label.get(field) or "").strip() for field in fields)


def review(data, images):
    groups = data.get("groups") or []
    chips = data.get("chips") or {}
    targets, occurrences = defaultdict(set), defaultdict(set)
    group_names, assigned, disabled = {}, set(), set()
    protected = {img for chip in chips.values()
                 if chip.get("src") != "ai" or chip.get("userConfirmed") or chip.get("userMoved")
                 for img in chip.get("images") or []}
    differences, appendix = [], []
    tray = missing_quantity = duplicate_parts = 0
    repeated = []
    for i, group in enumerate(groups, 1):
        label = f"G{i}"
        group_names[group["id"]] = label
        item = group.get("item") or {}
        units = max(0, int(float(group.get("units") or 0)))
        tray += len(group.get("tray") or [])
        seen_parts = {}
        for j, part in enumerate([item, *(item.get("phu_kien") or [])]):
            key = (part.get("key") or f"a{j}") if j else "main"
            row = f"{label}.A{j}" if j else f"{label}.M"
            for code in codes(part):
                targets[code].add(row)
            count = round(units * (float(part.get("sl_moi_may") or 0) if j else 1), 6)
            if count <= 0:
                missing_quantity += 1
            if j:
                # A suspicion, not a merge: identical parts can belong to different kits.
                name = " ".join(unicodedata.normalize("NFC", part.get("ten") or "").casefold().split()).strip(" -+:.,")
                signature = (name, count, (part.get("don_vi") or "").strip().casefold(), tuple(codes(part)))
                if name and signature in seen_parts:
                    duplicate_parts += 1
                    if len(repeated) < 5:
                        repeated.append([i, seen_parts[signature], j])
                else:
                    seen_parts[signature] = j
                if not part.get("co_tem"):
                    disabled.add(row)
                    continue
            override = (group.get("overrides") or {}).get(key) or {}
            facts = (group.get("facts") or {}).get(key) or []
            assigned.update(f["image"] for f in facts if isinstance(f, dict) and f.get("image") and _has_metadata(f))
            # A catalog model alone is not a label observation. One LOT can cover many units.
            has_metadata = (_has_metadata(part, ("ref", "lot", "year", "nam", "nam_sx"))
                            or _has_metadata(override, ("ref", "lot", "year"))
                            or any(_has_metadata(f) for f in facts if isinstance(f, dict)))
            sns = set()
            for col in ((group.get("cells") or {}).get(key) or [])[:units]:
                for cid in col:
                    chip = chips.get(cid) or {}
                    assigned.update(chip.get("images") or [])
                    sn = (chip.get("sn") or "").strip()
                    if sn:
                        sns.add(sn.upper())
                        occurrences[sn.upper()].add(row)
                    elif _has_metadata(chip):
                        has_metadata = True
            draft = (group.get("source") or {}).get("kind") == "draft"
            documented = {s.strip() for s in part.get("sn_doc") or [] if isinstance(s, str) and s.strip()}
            original = documented if draft else set()
            if count != len(sns) and (sns or documented or not has_metadata):
                differences.append(dict(row=row, expected=count, placed=len(sns), draft=len(original)))
            if override.get("phu_luc") or len(sns or original) >= 30:
                appendix.append(row)

    def stamp(image):
        return image["taken_at"] if image["taken_src"] == "exif" and image["taken_at"] else None

    stats, candidates = Counter(), []
    order, images = ordered_with_source(images)
    for n, image in enumerate(images, 1):
        if stamp(image) is None:
            stats["no_exif"] += 1
        if image["status"] != "done":
            stats["in_progress" if image["status"] in ("pending", "analyzing") else "failed"] += 1
            continue
        gid = image["group_id"] or image["pool_group"]
        if gid == "-" or (data.get("userSkip") or {}).get(image["id"]):
            stats["skipped"] += 1
            continue
        if not gid:
            stats["no_machine"] += 1
        if image["id"] in assigned or image["id"] in protected:
            continue
        ai = verify.stored_photo(json.loads(image["ai"] or "{}") or {})
        if ai.get("photo") not in ("tem", "khong_sn", "khong_model"):
            continue
        if not ai.get("sn"):
            ai = verify.validate_codes(ai)
        matches = sorted({row for code in codes(ai) for row in targets[code]})
        if matches:
            eligible = (len(matches) == 1 and matches[0] not in disabled and
                        (not gid or matches[0].split(".")[0] == group_names.get(gid)))
            candidates.append(dict(photo=n, exif=stamp(image) is not None, machine=group_names.get(gid),
                                   eligible=eligible, has_sn=bool(ai.get("sn")),
                                   has_metadata=bool(ai.get("ref") or ai.get("lot") or ai.get("year")),
                                   match_count=len(matches), matches=matches[:5]))

    sources = data.get("cfg_sources") or []
    return {
        "step1": dict(groups=len(groups), sources=len(sources), unidentified=sum(not s.get("machines") for s in sources),
                      selected_stts=len(data.get("cfg_stts") or []), missing_quantity=missing_quantity,
                      unplaced=len((data.get("cfg_draft") or {}).get("unplaced") or []),
                      duplicate_parts=duplicate_parts, repeated=repeated),
        "step2": dict(photos=len(images), order=order, **stats),
        "step3": dict(tray=tray, candidate_count=len(candidates), candidates=candidates[:30]),
        "step4": dict(duplicate_sn_across_rows=sum(len(v) > 1 for v in occurrences.values()),
                      differences=len(differences), sample=differences[:30], appendix_count=len(appendix), appendix=appendix[:30]),
    }


def summary(evidence):
    """Only counts and synthetic row positions may be returned to the paired UI."""
    fields = {
        "step1": ("groups", "sources", "unidentified", "missing_quantity", "unplaced", "duplicate_parts"),
        "step2": ("photos", "in_progress", "failed", "no_exif", "no_machine"),
        "step3": ("tray", "candidate_count"),
        "step4": ("duplicate_sn_across_rows", "differences", "appendix_count"),
    }
    result = {}
    for step, keys in fields.items():
        row = evidence.get(step, {})
        result[step] = {k: row[k] for k in keys if type(row.get(k)) is int}
    result["step1"]["repeated"] = [p for p in evidence.get("step1", {}).get("repeated", [])[:5]
                                   if len(p) == 3 and all(type(i) is int and i > 0 for i in p)]
    return result


def snapshot(path, cert_id):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        cert = db.execute("SELECT data FROM certificates WHERE id=?", (cert_id,)).fetchone()
        if not cert:
            raise SystemExit("The selected certificate was not found.")
        images = db.execute(
            "SELECT id, group_id, pool_group, filename, taken_at, taken_src, status, ai, created_at, pool_path, pool_seq FROM images "
            "WHERE cert_id=? AND purged=0 ORDER BY created_at, id", (cert_id,)
        ).fetchall()
    from .astra_judge import cases
    data, images = json.loads(cert["data"]), [dict(row) for row in images]
    evidence = review(data, images)
    if not evidence["step2"].get("in_progress"):
        batch = cases(data, images)
        if batch:
            evidence["cases"] = batch
    return evidence


def demo():
    data = {"groups": [{"id": "g", "units": 1, "item": {"model": "TEST100", "phu_kien": [
        {"key": "a1", "ref": "DEMO-204", "co_tem": True, "sl_moi_may": 1}]}}]}
    photo = dict(id="i", group_id="g", pool_group=None, filename="IMG_001.jpg", taken_at=1, taken_src="exif",
                 status="done", ai=json.dumps({"photo": "tem", "ref": "Demo204", "text": "REF Demo204"}))
    return {"demo": True, **review(data, [photo])}
