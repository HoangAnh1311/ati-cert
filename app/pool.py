"""Certificate-level photo pool: one folder of photos for a whole certificate, split over its groups (equipment).

Photos dropped on the certificate-level zone are stored without a group. After the usual single AI read, `assign` gives
each one a group by evidence, strongest first:
- codes printed on it that belong to exactly one group: the model / REF / product code / LOT / expected SNs (sn_doc) the
  request lists, or the codes of photos already in that group;
- request-sheet photos (app.sequence.is_paper) whose pointed line names one group;
- distinctive name / maker words of one group printed on it (words two groups share say nothing);
- the subfolder it came from, when the folder name matches one group (STT, name, model).
That evidence then goes through the shooting-order model of app.sequence.segment: the timeline is cut at request-sheet
photos with a readable pointer, at folder changes and at long pauses; a segment takes the pointed group unless a printed
code of another group says otherwise, an unmarked one the group its labels show, a lone label against its run is a
suspected misread. A photo in the wrong group is the costliest outcome, so conflicting or weak evidence leaves it in the
"Unassigned equipment" tray with ranked suggestions; an AI row pick only counts when its row name is unique to one group.
Once assigned, the group's own app.sequence / app.fuse placement runs unchanged."""
import json
import re
import threading
import time
import unicodedata
from collections import defaultdict
from typing import Optional

from . import db, sequence, verify, vision

POOL = "_pool"  # group_id an upload form sends for the certificate-level zone (stored as '')
SKIP = "-"  # the user said: no group
SEP = "/"  # merged prompt rows are "<group id>/<row key>"
MAX_ROWS = 60

STRONG, MEDIUM = 2, 1
TUNE = {
    "words_min": 2,  # distinctive words a photo must show for word evidence
    "stt": True,  # a sheet photo's STT counts as (medium) evidence
    "learn": True,  # codes of photos placed by strong evidence vouch for other photos
    "strong_beats_medium": True,  # a code of X outweighs words of Y on the same photo
}

YEAR = re.compile(r"(19|20)\d\d")
UNIT = sequence.UNIT
NOISE = {"LOT", "REF", "SN", "MODEL", "TYPE", "CAT", "MADE", "IN", "NO", "QTY", "MFG", "EXP", "DATE", "SER", "PN", "UDI"}
STOP = {"kèm", "chính", "nhiều", "lần", "người", "lớn", "trẻ", "em", "phù", "hợp", "phòng", "mới", "test", "tests", "model", "sản",
        "xuất", "nước", "chủ", "sở", "hữu", "tiêu", "chuẩn", "phụ", "kiện", "gồm", "theo", "đo", "đi", "mỗi", "tối", "thiểu", "ban",
        "đầu", "chạy", "thử", "số", "lượng", "năm", "ký", "mã", "hiệu", "nhãn", "xuất", "xứ", "co", "ltd", "inc", "gmbh", "corp",
        "corporation", "company", "limited", "made", "in", "tnhh", "công", "ty", "cty", "cổ", "phần", "thương", "mại", "bán", "trước",
        "sau", "trong", "ngoài", "được", "không", "là", "hoặc", "tên", "viết", "tắt", "loại", "khác"}
UNIT_DIR = re.compile(r"(?i)^\s*(máy|may|unit|thiết bị|thiet bi|tb|bộ|bo)\s*0*\d+\s*$")
LEAD_NUM = re.compile(r"^\s*(?:stt|mục|muc|tb|thiết bị|thiet bi|no\.?|số|so)?\s*[#.]?\s*0*(\d{1,3})(?:[.\s_)\-–]|$)", re.I)


def _code(text: str) -> str:
    return re.sub(r"[^0-9A-Z]", "", unicodedata.normalize("NFKD", text or "").upper())


def _fold(code: str) -> str:
    return code.translate(verify.LOOKALIKE)


def _is_code(c: str) -> bool:
    return len(c) >= 4 and bool(re.search(r"\d", c)) and not YEAR.fullmatch(c) and not UNIT.fullmatch(c)


def _grams(text: str, width: int = 4) -> set:
    """Every run of up to `width` adjacent alphanumeric tokens, joined ("LabUMat 2" -> LABUMAT2, "UPA-9901-3" -> UPA99013)."""
    toks = [t for t in re.findall(r"[0-9A-Z]+", unicodedata.normalize("NFKD", text or "").upper()) if t]
    out = set()
    for i in range(len(toks)):
        joined = ""
        for j in range(i, min(len(toks), i + width)):
            joined += toks[j]
            if len(joined) > 30:
                break
            out.add(joined)
    return out


def _words(text: str) -> set:
    return {w for w in vision.name_words(text) if len(w) > 2 and not w.isdigit() and w not in STOP}


def group_label(idx: int) -> str:
    return f"thiết bị {idx + 1:02d}"


class Vocab:
    """What a group's request lists: codes (with a digit), names (model / product code phrases without one), SNs, words, STT."""

    def __init__(self, group: dict, idx: int):
        self.gid, self.idx = group.get("id"), idx
        self.label = group_label(idx)
        item = group.get("item") or {}
        self.name = item.get("ten_hang") or ""
        self.codes, self.names, self.sns = {}, {}, {}
        self.words = set()
        stt = str(group.get("stt") or (group.get("source") or {}).get("stt") or "").strip()
        self.stt = stt.split(".")[0].lstrip("0") if re.fullmatch(r"\d{1,3}(\.\d+)*", stt) else ""
        parts = [("máy chính", item)] + [((a.get("ten") or "").lstrip("-+ ").strip(), a) for a in item.get("phu_kien") or []]
        for name, part in parts:
            what = "model" if part is item else f"“{name[:40]}”"
            for field in ("model", "ky_ma_hieu", "ref", "lot"):
                for piece in re.split(r"[;,\n]+|\s/\s", str(part.get(field) or "")):
                    self._phrase(piece, f"{'REF' if field == 'ref' else 'LOT' if field == 'lot' else 'model'} {piece.strip()} ({what})")
                    for tok in re.split(r"[/\s]+", piece):
                        self._phrase(tok, f"{'REF' if field == 'ref' else 'LOT' if field == 'lot' else 'mã'} {tok.strip()} ({what})", names=False)
            for line in part.get("dong_them") or []:
                for tok in re.findall(r"[0-9A-Za-z]+(?:[-.][0-9A-Za-z]+)*", str(line)):
                    self._phrase(tok, f"{tok} ({what})", names=False)
            for sn in part.get("sn_doc") or []:
                if len(_code(sn)) >= 4:
                    self.sns[_fold(_code(sn))] = f"SN {sn} ({what}, theo yêu cầu)"
            self.words |= _words(name if part is not item else "")
        for field in ("ten_hang", "nhan_hieu", "hang_sx", "chu_so_huu"):
            self.words |= _words(item.get(field))
        for m in re.finditer(r"(?i)\b(?:S/?N|serial)[^:：/]{0,20}[:：]([^\n]*)", item.get("mo_ta") or ""):
            for piece in re.split(r"\s/\s", m.group(1)):
                if re.search(r"[:：]", piece):
                    break  # the description's next field
                for sn in re.split(r"[;,/\s]+", piece):
                    if len(_code(sn)) >= 6 and re.search(r"\d", sn):
                        self.sns.setdefault(_fold(_code(sn)), f"SN {sn} (máy chính, theo yêu cầu)")

    def _phrase(self, text: str, desc: str, names: bool = True) -> None:
        c = _code(text)
        if c in NOISE or len(c) < 4:
            return
        if _is_code(c):
            self.codes.setdefault(c, desc)
        elif names and len(c) >= 5 and not c.isdigit():
            self.names.setdefault(c, desc)


def vocabularies(groups: list[dict]) -> list[Vocab]:
    """Per group, minus everything another group lists too (a shared printer, maker or accessory name tells nothing)."""
    vocabs = [Vocab(g, i) for i, g in enumerate(groups)]
    shared = set()
    for attr in ("codes", "names", "sns"):
        seen = defaultdict(int)
        for v in vocabs:
            for c in getattr(v, attr):
                seen[c] += 1
        shared |= {c for c, n in seen.items() if n > 1}
        for v in vocabs:
            setattr(v, attr, {c: d for c, d in getattr(v, attr).items() if seen[c] == 1})
    seen = defaultdict(int)
    for v in vocabs:
        for w in v.words:
            seen[w] += 1
    for v in vocabs:
        v.words = {w for w in v.words if seen[w] == 1}
    return vocabs, shared


# ---------- what a photo shows ----------

class Seen:
    """The printed evidence of one photo: grams of its transcribed text, its code fields, SNs, words."""

    def __init__(self, ai: dict, path: str = ""):
        ai = ai or {}
        self.paper = sequence.is_paper(ai) if ai else False
        text = "\n".join(x for x in (ai.get("text") or "", ai.get("pointer_line") or "") if x)
        self.grams = _grams(text)
        self.has_text = bool(text.strip())
        self.fields = {}
        for field in ("ref", "lot"):
            for piece in re.split(r"[;,/\s]+", ai.get(field) or ""):
                c = _code(piece)
                if len(c) >= 3:
                    self.fields[c] = field.upper()
        model = _code(ai.get("model"))
        self.model = model if len(model) >= 4 else ""
        self.model_printed = bool(self.model and (not self.has_text or self.model in self.grams or any(
            self.model in g for g in self.grams if len(g) <= len(self.model) + 4)))
        sns = [ai.get("sn") or "", *(ai.get("sn_list") or []), ai.get("dropped_sn") or ""]
        self.sns = {_fold(_code(s)) for s in sns if len(_code(s)) >= 4}
        self.sn_codes = {_code(s) for s in sns if len(_code(s)) >= 4}
        self.words = _words(f"{ai.get('text') or ''}\n{ai.get('pointer_line') or ''}\n{ai.get('maker') or ''}")
        top = str(ai.get("pointer_stt") or "").strip().split(".")[0].lstrip("0")
        self.stt = top if self.paper and top.isdigit() else ""
        self.codes = self.grams | set(self.fields) | ({self.model} if self.model_printed else set()) | self.sn_codes
        tokens = {_code(t) for t in re.findall(r"[0-9A-Za-z]+(?:[-.][0-9A-Za-z]+)*", ai.get("text") or "")}
        # the photo's own identifying codes, to tell whether it fits a run of another group's photos
        self.own = {c for c in tokens | set(self.fields) | ({self.model} if self.model_printed else set()) | self.sn_codes
                    if _is_code(c) and len(c) >= 5}
        self.folder = folder_of(path)


def folder_of(path: str) -> str:
    parts = [p for p in re.split(r"[\\/]+", path or "") if p][:-1]
    dirs = [p for p in parts if not UNIT_DIR.match(p)]
    return "/".join(dirs)


def _hits(seen: Seen, v: Vocab, learned: dict) -> list[tuple[int, str]]:
    """(level, why) for every piece of `v`'s vocabulary the photo shows."""
    out = []
    for sn in seen.sns:
        if sn in v.sns:
            out.append((STRONG, v.sns[sn]))
    for c in seen.codes:
        if c in v.codes:
            if c.isdigit() and len(c) < 5 and seen.fields.get(c) is None:
                continue  # a bare 4-digit number on the text is too common to say anything alone
            out.append((STRONG, v.codes[c]))
        elif c in v.names:
            out.append((MEDIUM, v.names[c]))
    if not out:
        for c in seen.grams:
            if len(c) >= 6 and _is_code(c):
                near = next((k for k in v.codes if len(k) >= 6 and (c.startswith(k) or k.startswith(c)) and abs(len(c) - len(k)) <= 3), None)
                if near:
                    out.append((STRONG, v.codes[near]))
                    break
    for c in seen.sn_codes | set(seen.fields) | ({seen.model} if seen.model_printed else set()):
        if c in learned.get(v.gid, {}):
            out.append((STRONG, f"mã {c} giống ảnh đã xếp vào {v.label}"))
    words = seen.words & v.words
    if len(words) >= TUNE["words_min"]:
        out.append((MEDIUM, "chữ “" + ", ".join(sorted(words)[:4]) + "”"))
    if TUNE["stt"] and seen.stt and seen.stt == v.stt:
        out.append((MEDIUM, f"ảnh giấy yêu cầu chỉ STT {seen.stt}"))
    return out


def _folder_group(folder: str, vocabs: list[Vocab]) -> tuple[Optional[str], str]:
    """The one group a subfolder name points at: its STT number, its model / codes, or two of its distinctive words."""
    for name in reversed(folder.split("/")) if folder else []:
        hits = set()
        grams = _grams(name)
        for v in vocabs:
            if any(c in grams for c in (*v.codes, *v.names)) or len(_words(name) & v.words) >= 2:
                hits.add(v.gid)
        m = LEAD_NUM.match(name)
        if not hits and m:
            n = m.group(1).lstrip("0")
            by_stt = {v.gid for v in vocabs if v.stt and v.stt == n}
            if not any(v.stt for v in vocabs):
                by_stt = {v.gid for v in vocabs if str(v.idx + 1) == n}
            hits |= by_stt
        if len(hits) == 1:
            return hits.pop(), name
        if hits:
            return None, name
    return None, ""


# ---------- order ----------

def _nat(name: str) -> list:
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name or "")]


def order(images: list[dict]) -> list[dict]:
    """Capture order: EXIF time when every photo has one, else the camera's file counter, else the order the files were
    picked in (pool_seq: drop time + position in the naturally sorted folder listing), else upload order."""
    if images and all(i.get("taken_src") == "exif" and i.get("taken_at") for i in images):
        return sorted(images, key=lambda i: (i["taken_at"], _nat(i.get("filename"))))
    if images and all(sequence.CAMERA_NAME.match(i.get("filename") or "") for i in images) and \
            len({folder_of(i.get("pool_path") or "") for i in images}) == 1:
        return sorted(images, key=lambda i: _nat(i.get("filename")))
    return sorted(images, key=lambda i: (i.get("pool_seq") or 0, i.get("created_at") or 0))


# ---------- assignment ----------

def _short(why: list[str]) -> str:
    return "; ".join(dict.fromkeys(why))[:240]


def assign(pool: list[dict], groups: list[dict], placed: list[dict] = (), fixed: dict = None) -> dict:
    """{image_id: {"group", "src", "via", "low", "sugg"}} for the pool photos.
    pool: the pool photos (image dicts, with ai / pool_path / pool_seq); placed: photos already in a group (group_id set),
    their codes vouch for that group; fixed: {image_id: group id or SKIP} the user chose (or locked by a reviewed chip).
    src: user | only | code | words | sheet | folder | seq | "" (tray)."""
    fixed = dict(fixed or {})
    gids = [g.get("id") for g in groups]
    out = {}
    if not groups:
        return {i["id"]: _result("", "", [], False, []) for i in pool}
    vocabs, shared = vocabularies(groups)
    by_id = {v.gid: v for v in vocabs}
    label = {v.gid: v.label for v in vocabs}
    ordered = order(pool)
    seen = {i["id"]: Seen(i.get("ai") if i.get("status") == "done" else None, i.get("pool_path") or "") for i in ordered}
    done = {i["id"] for i in ordered if i.get("status") == "done" and i.get("ai")}
    for i in ordered:
        f = fixed.get(i["id"])
        if f is not None and (f == SKIP or f in gids):
            out[i["id"]] = _result(f, "user", ["bạn đã chọn"], False, [])
    if len(groups) == 1:
        for i in ordered:
            out.setdefault(i["id"], _result(gids[0], "only", ["chứng thư chỉ có một thiết bị"], False, []) if i["id"] in done
                           else _result("", "", [], False, []))
        return out

    learned = defaultdict(dict)
    listed = {c: v.gid for v in vocabs for c in (*v.codes, *v.names)}
    expected = {sn for v in vocabs for sn in v.sns}

    def shared_device(s):
        """The photo shows a code two groups list (a printer both have) and no expected SN of one group."""
        return bool(s.codes & shared) and not (s.sns & expected)

    def vouching():
        """(photo, group) pairs whose codes may vouch for their group: photos placed in a group, photos the user put in one,
        photos placed by a code. A photo that shows a code two groups list (a printer both groups have) vouches for nothing."""
        pairs = [(p, p.get("group_id")) for p in placed] + [(i, out[i["id"]]["group"]) for i in ordered
                                                          if i["id"] in out and out[i["id"]]["src"] in ("user", "code")]
        for img, gid in pairs:
            if gid in by_id and img.get("ai"):
                s = seen.get(img.get("id")) or Seen(img["ai"])
                if not shared_device(s):
                    yield s, gid

    def learn():
        owner = defaultdict(set)
        for s, gid in vouching():
            for c in s.sn_codes | set(s.fields) | ({s.model} if s.model_printed else set()):
                if _is_code(c) and len(c) >= 5 and c not in shared:
                    owner[c].add(gid)
        learned.clear()
        for c, owners in owner.items():
            gid = next(iter(owners))
            if len(owners) == 1 and listed.get(c, gid) == gid:
                learned[gid][c] = True

    folders = {}
    for i in ordered:
        fo = seen[i["id"]].folder
        if fo not in folders:
            folders[fo] = _folder_group(fo, vocabs)

    def evidence(iid):
        s = seen[iid]
        levels = {}
        for v in vocabs:
            hits = _hits(s, v, learned)
            if hits:
                levels[v.gid] = (max(h[0] for h in hits), [h[1] for h in hits])
        return levels

    state = {}  # iid -> ("S"|"M"|"X"|"", gid, why, sugg)
    for _ in range(3 if TUNE["learn"] else 1):
        if TUNE["learn"]:
            learn()
        changed = False
        for i in ordered:
            iid = i["id"]
            if iid in out and out[iid]["src"] == "user":
                continue
            if iid not in done:
                state[iid] = ("", None, [], [])
                continue
            lv = evidence(iid)
            strong = [g for g, (l, _) in lv.items() if l == STRONG]
            medium = [g for g, (l, _) in lv.items() if l == MEDIUM]
            fg, fname = folders.get(seen[iid].folder, (None, ""))
            if len(strong) == 1 and (not medium or TUNE["strong_beats_medium"]) and (not fg or fg == strong[0]):
                st = ("S", strong[0], lv[strong[0]][1], [])
            elif len(strong) > 1 or (strong and (medium and not TUNE["strong_beats_medium"] or fg and fg != strong[0])):
                cand = strong + [g for g in medium if g not in strong] + ([fg] if fg and fg not in strong else [])
                st = ("X", None, [], [(g, _short(lv[g][1]) if g in lv else f"thư mục “{fname}”") for g in cand])
            elif len(medium) == 1 and (not fg or fg == medium[0]):
                st = ("M", medium[0], lv[medium[0]][1], [])
            elif medium:
                cand = medium + ([fg] if fg and fg not in medium else [])
                st = ("X", None, [], [(g, _short(lv[g][1]) if g in lv else f"thư mục “{fname}”") for g in cand])
            elif fg:
                st = ("F", fg, [f"thư mục “{fname}”"], [])
            else:
                st = ("P" if seen[iid].paper else "", None, [], [])
            changed |= state.get(iid) != st
            state[iid] = st
            if st[0] == "S":
                out[iid] = _result(st[1], "code", st[2], False, [])
            elif iid in out:
                del out[iid]
        if not changed:
            break

    # what each group's photos show so far: a photo filled in by shooting order must show nothing of another group's
    prof_codes, prof_words = defaultdict(set), defaultdict(set)
    for v in vocabs:
        prof_codes[v.gid] |= set(v.codes) | set(v.names) | set(v.sns) | set(learned.get(v.gid, {}))
        prof_words[v.gid] |= v.words
    for img, gid in [(p, p.get("group_id")) for p in placed] + [(i, out[i["id"]]["group"]) for i in ordered if i["id"] in out]:
        if gid in by_id and img.get("ai"):
            s = seen.get(img.get("id")) or Seen(img["ai"])
            if not shared_device(s):
                prof_codes[gid] |= s.own
                prof_words[gid] |= s.words
    for prof in (prof_codes, prof_words):
        count = defaultdict(int)
        for vals in prof.values():
            for c in vals:
                count[c] += 1
        for gid in list(prof):
            prof[gid] = {c for c in prof[gid] if count[c] == 1}

    def fit(s):
        """The photo against a group's photos: "match" (a code / two words of theirs), "conflict" (a code of another
        group's), "foreign" (identifying codes none of theirs show: not filled in by shooting order alone)."""
        def check(gid, codes, words):
            if shared_device(s):
                return ""
            if s.own & (prof_codes[gid] | codes) or len(s.words & (prof_words[gid] | words)) >= 2:
                return "match"
            if any(s.own & prof_codes[g] for g in by_id if g != gid):
                return "conflict"
            return "foreign" if s.own else ""
        return check

    # the shooting routine (app.sequence.segment): a request-sheet photo pointing at a group opens its segment; printed
    # evidence on the labels decides against the pen; the AI's group pick only weighs in last
    rows = [{**r, "key": f"{g['id']}{SEP}{r['key']}"} for g in groups for r in vision.labeled_rows(g.get("item") or {})]
    names = defaultdict(set)
    for r in rows:
        names[_fold_name(r["ten"])].add(r["key"].split(SEP)[0])
    steps, kept = [], {}
    for i in ordered:
        iid, s = i["id"], seen[i["id"]]
        if iid in out and out[iid]["group"] == SKIP:
            continue
        ai = i.get("ai") or {}
        st = state.get(iid) or ("", None, [], [])
        step = sequence.Step(iid, sequence.taken(i), s.folder)
        steps.append(step)
        if iid in out and out[iid]["src"] == "user":
            step.own, step.level = out[iid]["group"], sequence.USER
            continue
        if iid not in done:
            continue
        sheet, line = sequence.sheet_row(ai, rows) if not s.paper else (False, "")
        if s.paper or sheet:
            pointer = str(ai.get("pointer") or "")
            ptr = pointer.split(SEP)[0] if pointer.split(SEP)[0] in by_id else ""
            printed = st[1] if st[0] in ("S", "M") else ""
            step.ptr = ptr or printed or line.split(SEP)[0]
            step.weak = bool(ptr and printed and ptr != printed) or not (ptr or printed)
            step.line = pointer if ptr else line
            step.marker = bool(step.ptr)
            continue
        step.codes, step.words, step.serial, step.fit = set(s.own), set(s.words), bool(s.sns), fit(s)
        kind = str(ai.get("kind") or "")
        pick = kind.split(SEP)[0] if SEP in kind else ""
        row = next((r for r in rows if r["key"] == kind), None)
        step.ai = pick if pick in by_id and row and len(names[_fold_name(row["ten"])]) == 1 else ""
        if st[0] in ("S", "M", "F"):
            step.own, step.why = st[1], _short(st[2])
            step.level = sequence.PRINTED if st[0] == "S" else sequence.WORDS
            kept[iid] = {"S": "code", "M": "words", "F": "folder"}[st[0]]
        elif st[0] == "X":
            kept[iid] = st
        elif step.ai:
            step.own, step.level, step.why = step.ai, sequence.AI, "AI đoán (chưa có bằng chứng in trên tem)"
    placed_by = sequence.segment(steps, lambda g: label.get(g, g))
    for step in steps:
        iid, p = step.id, placed_by.get(step.id) or sequence.placement()
        if iid in out and out[iid]["src"] == "user":
            continue
        k = kept.get(iid)
        if isinstance(k, tuple):
            out[iid] = _result("", "", [], False, k[3])
        elif p["target"]:
            src = k if k and step.own == p["target"] else {"tem": "code", "words": "words", "sheet": "sheet"}.get(p["src"], "seq")
            out[iid] = _result(p["target"], src, [p["why"]], p["conf"] < 0.75 or src in ("seq", "words"), p["sugg"])
        else:
            out[iid] = _result("", "", [p["why"]] if p["why"] else [], False, p["sugg"])
    for i in ordered:
        out.setdefault(i["id"], _result("", "", [], False, []))
        r = out[i["id"]]
        if not r["group"]:
            ai_group = ((i.get("ai") or {}).get("kind") or "").split(SEP)[0]
            if ai_group in by_id and ai_group not in [s["group"] for s in r["sugg"]]:
                r["sugg"].append({"group": ai_group, "why": "AI đoán (chưa có bằng chứng in trên tem)"})
            r["sugg"] = r["sugg"][:3]
    return out


def _fold_name(name: str) -> str:
    return " ".join(sorted(vision.name_words(name)))


def _result(group, src, via, low, sugg) -> dict:
    return {"group": group or "", "src": src, "via": _short(via) if via else "", "low": bool(low),
            "sugg": [s if isinstance(s, dict) else {"group": s[0], "why": s[1]} for s in sugg]}


# ---------- vision prompt for a pool photo ----------

def prompt_rows(groups: list[dict]) -> list[dict]:
    """The candidate rows of every group, keyed "<group id>/<row key>" (mains first, then labelled accessories, capped)."""
    mains, labelled, rest = [], [], []
    for n, g in enumerate(groups):
        item = g.get("item")
        if not item:
            continue
        for r in vision.labeled_rows(item):
            row = {**r, "key": f"{g['id']}{SEP}{r['key']}"}
            if r["key"] == "main":
                row["ten"] = f"Máy chính của {group_label(n)}: {item.get('ten_hang') or ''}".strip()
                mains.append(row)
            elif r["model"]:
                labelled.append(row)
            else:
                rest.append(row)
    return (mains + labelled + rest)[:MAX_ROWS]


def vision_context(data: dict, row) -> tuple[dict, Optional[list], str]:
    """(item, rows, for_group) to read a pool photo with: the group the user put it in, else every group's rows."""
    groups = data.get("groups") or []
    info = _info(row)
    chosen = next((g for g in groups if g.get("id") == info.get("user") and g.get("item")), None)
    if chosen:
        return chosen["item"], None, chosen["id"]
    merged = {"ten_hang": "chưa rõ – một trong các thiết bị trong danh sách dưới đây", "model": "",
              "phu_kien": [g["item"] for g in groups if g.get("item")] + [a for g in groups if g.get("item") for a in g["item"].get("phu_kien") or []]}
    return merged, prompt_rows(groups), ""


# ---------- database glue ----------

def _info(row) -> dict:
    try:
        return json.loads(row["pool_info"] or "{}")
    except (KeyError, IndexError, TypeError, ValueError):
        return {}


def effective(row, ai: Optional[dict]) -> tuple[str, Optional[dict], Optional[dict]]:
    """(group_id, ai, pool) as the API shows a row: a pool photo appears in its assigned group ('' = tray), its AI row
    pick remapped to that group's row keys; pool = what the client shows about the assignment."""
    try:
        raw_group = row["group_id"]
        pool_group = row["pool_group"]
    except (KeyError, IndexError):
        return row["group_id"], ai, None
    if raw_group:
        return raw_group, ai, None
    info = _info(row)
    group = pool_group if pool_group and pool_group != SKIP else ""
    if ai:
        ai = dict(ai)
        for field, empty in (("kind", "other"), ("pointer", "")):
            value = ai.get(field) or ""
            if SEP in value:
                g, key = value.split(SEP, 1)
                ai[f"{field}_pool"] = value
                ai[field] = key if g == group else empty
            elif ai.get("for_group") and ai["for_group"] != group and value not in ("", "none", "other"):
                ai[field] = empty
    pool = {"src": info.get("src", ""), "via": info.get("via", ""), "low": bool(info.get("low")), "sugg": info.get("sugg") or [],
            "user": info.get("user"), "skip": pool_group == SKIP, "path": row["pool_path"] or ""}
    return group, ai, pool


_clean: dict = {}
_refreshing = threading.Lock()


def refresh(cert_id: str, force: bool = False) -> int:
    """Re-assign the cert's pool photos when anything changed since the last pass (photos, AI results, groups, chips);
    writes only rows whose assignment changed. Returns the number of rows updated."""
    with _refreshing:
        return _refresh(cert_id, force)


def _refresh(cert_id: str, force: bool) -> int:
    sig_row = db.query_one("SELECT COUNT(*) AS n, MAX(updated_at) AS t, SUM(group_id='') AS p FROM images WHERE cert_id=?", (cert_id,))
    cert = db.query_one("SELECT data, updated_at FROM certificates WHERE id=?", (cert_id,))
    if not cert or not sig_row["p"]:
        return 0
    sig = (sig_row["n"], sig_row["t"], cert["updated_at"])
    if not force and _clean.get(cert_id) == sig:
        return 0
    data = json.loads(cert["data"])
    groups = [g for g in data.get("groups") or [] if g.get("id")]
    gids = {g["id"] for g in groups}
    rows = db.query("SELECT * FROM images WHERE cert_id=? AND purged=0", (cert_id,))
    pool_rows = [r for r in rows if not r["group_id"]]
    placed = [db.image_to_dict(r) for r in rows if r["group_id"] and r["status"] == "done"]
    imgs = []
    fixed = {}
    locked = _locked(data)
    for r in pool_rows:
        d = db.image_to_dict(r)
        d["ai"] = json.loads(r["ai"]) if r["ai"] else None
        d["pool_path"], d["pool_seq"] = r["pool_path"], r["pool_seq"]
        info = _info(r)
        if info.get("user") is not None and (info["user"] == SKIP or info["user"] in gids):
            fixed[r["id"]] = info["user"]
        elif r["pool_group"] in gids and r["id"] in locked.get(r["pool_group"], ()):
            fixed[r["id"]] = r["pool_group"]
        imgs.append(d)
    result = assign(imgs, groups, placed, fixed)
    n = 0
    for r in pool_rows:
        res = result.get(r["id"]) or _result("", "", [], False, [])
        info = _info(r)
        user = info.get("user") if info.get("user") is not None and (info["user"] == SKIP or info["user"] in gids) else None
        new = {"src": res["src"] if user is None else "user", "via": res["via"], "low": res["low"], "sugg": res["sugg"]}
        if user is not None:
            new["user"] = user
        if r["id"] in fixed and user is None:
            new.update(src=info.get("src") or "code", via=info.get("via") or "", low=False, locked=True)
        group = res["group"]
        if r["pool_group"] != group or info != new:
            db.execute("UPDATE images SET pool_group=?, pool_info=? WHERE id=?", (group, json.dumps(new, ensure_ascii=False), r["id"]))
            n += 1
    after = db.query_one("SELECT COUNT(*) AS n, MAX(updated_at) AS t FROM images WHERE cert_id=?", (cert_id,))
    _clean[cert_id] = (after["n"], after["t"], cert["updated_at"])
    return n


def _locked(data: dict) -> dict:
    """{group id: image ids} of chips the reviewer confirmed, moved or edited: their photos stay where they are."""
    chips = data.get("chips") or {}
    out = defaultdict(set)
    for g in data.get("groups") or []:
        ids = [cid for cols in (g.get("cells") or {}).values() for col in cols for cid in col] + list(g.get("tray") or [])
        for cid in ids:
            c = chips.get(cid) or {}
            if c.get("src") != "ai" or c.get("userConfirmed") or c.get("userMoved"):
                out[g.get("id")].update(c.get("images") or [])
    return out


def set_user(cert_id: str, ids: list[str], group: Optional[str]) -> int:
    """The user's choice for pool photos: a group id, SKIP, or None to let the assigner decide again."""
    rows = db.query(f"SELECT * FROM images WHERE cert_id=? AND group_id='' AND id IN ({','.join('?' * len(ids))})", (cert_id, *ids))
    for r in rows:
        info = _info(r)
        if group is None:
            info.pop("user", None)
            info["src"] = ""
        else:
            info.update(user=group, src="user", via="bạn đã chọn", low=False)
        db.execute("UPDATE images SET pool_group=?, pool_info=? WHERE id=?",
                   (group if group is not None else r["pool_group"], json.dumps(info, ensure_ascii=False), r["id"]))
    refresh(cert_id, force=True)
    return len(rows)


def tray_count(cert_id: str) -> int:
    refresh(cert_id)
    row = db.query_one("SELECT COUNT(*) AS n FROM images WHERE cert_id=? AND group_id='' AND purged=0 AND (pool_group IS NULL OR pool_group='')",
                       (cert_id,))
    return row["n"] if row else 0


def warn(cert_id: str, preview: dict) -> dict:
    n = tray_count(cert_id)
    if n:
        text = f"Còn {n} ảnh chưa xếp vào thiết bị (khay “Chưa xếp thiết bị” ở bước 2) – các ảnh này không được đưa vào chứng thư."
        preview.setdefault("general", []).append(text)
    return preview


def stamp() -> float:
    """pool_seq of a drop: its time, so later drops sort after earlier ones."""
    return time.time()
