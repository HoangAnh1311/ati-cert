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


