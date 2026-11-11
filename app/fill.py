"""Fill one certificate row from the label photos assigned to it: the exact values to print, or flags.

Print order (inspector's rule 7): Model if the label prints one, else REF; then LOT; then SN; then Year of manufacture. A row may
hold several REF/LOT (or REF/SN) pairs of different sub-parts: they are kept together in `pairs`.
A value is printed only when
  (a) a decoded barcode gives it (app.barcode fields(): {gtin, lot, sn, ref, year}, stored on the photo or its ai as "barcode"),
  (b) 2+ photos read it character for character, or
  (c) one clear read agrees with the request (a code the row, its parents or the machine list) or with the format of the
      row's values confirmed by (a)/(b) (same length and letter/digit shape, same first half: PS0744 -> PS0745);
otherwise it goes to `flags`, its candidates to `candidates`. Reads equal up to look-alike characters (O/0, I/1, S/5, B/8…)
are one value: the majority of the photos wins, a tie is settled by the confirmed values' format or flagged.
A model / REF counts only when the photo's transcript prints it, and is suspect when the maker of the request line that lists
it contradicts the photo's maker or the row's maker (the vision prompt's candidate list gets copied onto labels).
The number of distinct serials is checked against the row's quantity; the year must be printed (mfg date, GS1 (11), MFG)
and is never in the future.
"""
import re
import time
from collections import Counter, defaultdict
from typing import Iterable, List, Optional, TypedDict

from . import sequence, verify
from .certdraft import LabelFields

FOLD = verify.LOOKALIKE
LOOK = set("ODQILSBZG0125896")
CLEAR = 0.6
VALUE = re.compile(r"[0-9A-Za-z][0-9A-Za-z./-]*[0-9A-Za-z]|[0-9A-Za-z]")
LEAD = re.compile(r"(?i)^\s*(?:N[O0º°]\.?|NUMBER|#)?\s*[.:：#=-]?\s*")
MARKS = {
    "ref": re.compile(r"(?i)(?<![0-9A-Za-z])(?:REF|CAT(?:ALOG(?:UE)?)?\.?\s*(?:NO|#)|ART(?:ICLE)?\.?\s*NO)(?![0-9A-Za-z])"),
    "lot": re.compile(r"(?i)(?<![0-9A-Za-z])(?:LOT|BATCH)(?![0-9A-Za-z])"),
    "sn": verify.SN_MARKER,
    "model": re.compile(r"(?i)(?<![0-9A-Za-z])(?:MODEL[LO]?|MOD\.|TYPE(?=\s*:)|TYP(?=\s*:)|KÝ\s*MÃ\s*HIỆU|KIỂU)(?![0-9A-Za-z])|型号|型式"),
}
# a photo of paperwork the AI called a label (configuration sheet, factory inspection certificate, manual page): its
# "Model:" echoes the document, not the device's label
DOCUMENT = re.compile(r"(?i)certif(?:y|icate)|operator'?s\s+manual|user\s+manual|cam\s+kết|cung\s+cấp\s+(?:bao\s+gồm|kèm)|"
                      r"hãng,\s*nước\s+chủ\s+sở\s+hữu|cơ\s+sở\s+sản\s+xuất|số\s+lượng\s*:")
WORDS = {"REF", "LOT", "SN", "NO", "MODEL", "BATCH", "SERIAL", "NUMBER", "CAT", "TYPE", "QTY", "MFG", "EXP", "UDI", "GTIN", "PN"}
GS1_FIELD = {"10": "lot", "21": "sn", "240": "ref"}
EXPIRY = re.compile(r"(?i)(EXP|USE\s*BY|USE\s*BEFORE|\(17\)|HSD|HẠN|VALID|BEST\s*BEFORE|有效期|使用期限)[^0-9]{0,12}$")
MFG = re.compile(r"(?i)(MFG|MFD|MANUFACTURED|MANUFACTURING|MANUFACTURE\s*DATE|DATE\s*OF\s*MANUFACTURE|PROD(?:UCTION)?\.?\s*DATE|"
                 r"NSX|NGÀY\s*SX|NGÀY\s*SẢN\s*XUẤT|NĂM\s*SẢN\s*XUẤT|NĂM\s*SX|HERSTELLDATUM|FECHA\s*DE\s*FABRICACI[ÓO]N|"
                 r"DATA\s*DI\s*FABBRICAZIONE|生产日期|製造年月日?|製造日|\(11\)|🏭|⌂|\uE000)[^0-9]{0,12}$")
# a sterile pack always prints its expiry (hourglass), often as its only bare date: there a bare date gives no year
STERILE = re.compile(r"(?i)(?<![A-Z])(STERILE|STERILIZED|STERILISED|TIỆT\s*TRÙNG|STERIL)(?![A-Z])")
FULL_DATE = re.compile(r"(?<![0-9A-Za-z-])(?:((?:19|20)\d\d)[-./](\d{1,2})(?:[-./]\d{1,2})?|\d{1,2}[-./](\d{1,2})[-./]((?:19|20)\d\d))(?![0-9A-Za-z-])")
DATE = re.compile(r"(?<!\d)((?:19|20)\d\d)(?:[-./](\d{1,2}))?(?!\d)|(?<!\d)\d{1,2}[-./]((?:19|20)\d\d)(?!\d)")
USE_WITH = re.compile(r"(?i)(use\s+(only\s+)?with|for\s+use\s+with|compatible|suitable\s+for|to\s+be\s+used\s+with|chỉ\s+dùng\s+với|"
                      r"utilizzare\s+(solo\s+)?con|nur\s+mit|uniquement\s+avec)")
BULLET = re.compile(r"^\s*[-–•*·]\s*")
PACKAGE = re.compile(r"(?i)kiện\s*hàng\s*(?:số)?\s*[:：]?\s*\d+\s*/\s*\d+|\b(?:carton|case|package|box)\s*(?:no\.?)?\s*[:：]?\s*\d+\s*(?:/|of)\s*\d+")
CODE_LINE = re.compile(r"(?i)(model|ký mã hiệu|kí mã hiệu|ky ma hieu|mã hiệu|\bref\b|mã sản phẩm|cat\.?\s*no)[^:：\n]{0,20}[:：]\s*([^\n]+)")
MAKER_LINE = re.compile(r"(?i)(?:nhãn hiệu|hãng\s*(?:sx|sản xuất)[^:：\n]{0,30}|hãng)\s*[:：]?\s*([^\n(),;]+)")
GENERIC = {"CO", "LTD", "INC", "GMBH", "SPA", "S.P.A", "CORP", "CORPORATION", "COMPANY", "MEDICAL", "TECHNOLOGY", "GROUP", "LLC",
           "THE", "AND", "INTERNATIONAL", "INDUSTRIES", "SYSTEMS", "NƯỚC", "CHỦ", "SỞ", "HỮU", "CƠ", "SẢN", "XUẤT"}


class Pair(TypedDict, total=False):
    ref: str
    lot: List[str]
    sn: List[str]


def _n(text: str) -> str:
    return re.sub(r"[^0-9A-Z]", "", (text or "").upper())


def _fold(n: str) -> str:
    return n.translate(FOLD)


def _shape(n: str) -> str:
    return "".join("9" if c.isdigit() else "A" for c in n)


def _this_year() -> int:
    return time.localtime().tm_year


# ---------- the request: codes and makers ----------

def _maker_words(text: str) -> set:
    return {w for w in re.findall(r"[A-ZÀ-Ỹ][A-ZÀ-Ỹ0-9.&-]{2,}", (text or "").upper()) if w not in GENERIC}


def same_maker(a: str, b: str) -> Optional[bool]:
    """None when either maker is unknown; makers match on a word sharing its first 4 letters ("OPTIKUM" ~ "Optikon")."""
    wa, wb = _maker_words(a), _maker_words(b)
    if not wa or not wb:
        return None
    return any(x[:4] == y[:4] or x.startswith(y) or y.startswith(x) for x in wa for y in wb)


def _codes(lines: Iterable[str]) -> set:
    out = set()
    for line in lines:
        for m in CODE_LINE.finditer(line or ""):
            value = re.sub(r"\(.*?\)", "", m.group(2))
            for part in [value] + re.split(r"[;,]+|\s+/\s+", value):
                if len(_n(part)) >= 3:
                    out.add(_fold(_n(part)))
    return out


def _maker(lines: Iterable[str]) -> str:
    for line in lines:
        m = MAKER_LINE.search(line or "")
        if m and _maker_words(m.group(1)):
            return m.group(1).strip()
    return ""


def catalog(machine: dict) -> list[dict]:
    """[{"node", "codes", "maker", "chain"}] for the machine and every row under it; a row without its own maker inherits
    its parent's ("(integrated into the main unit)"). chain: ids of the row and its parents."""
    lines = [machine.get("title") or ""] + list(machine.get("lines") or [])
    top = {"node": machine, "codes": _codes(lines), "maker": _maker(machine.get("lines") or []), "chain": [id(machine)]}
    out = [top]

    def walk(nodes, parent):
        for node in nodes or []:
            own = [node.get("text") or ""] + list(node.get("lines") or [])
            entry = {"node": node, "codes": _codes(own), "maker": _maker(own) or parent["maker"], "chain": parent["chain"] + [id(node)]}
            out.append(entry)
            walk(node.get("children"), entry)

    walk(machine.get("children"), top)
    return out


