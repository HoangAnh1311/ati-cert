"""Serial markers, GS1 parsing, multi-SN split, look-alike matching and country names (no OCR, no LLM)."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from app import verify, vision

ok = n = 0


def check(title, got, want):
    global ok, n
    good = got == want
    ok += good
    n += 1
    print(f"{'OK ' if good else 'ERR'} [{title}] {got!r}" + ("" if good else f" ≠ {want!r}"))


for marker in ["SN", "S/N", "Serial No.", "SER.NO", "SNo", "S. No.", "Serien-Nr.", "Seriennummer", "N° de série", "Número de serie",
               "Numero de serie", "製造番号", "シリアル番号", "序列号", "出厂编号", "제조번호", "일련번호", "시리얼 번호", "(21)", "Service Tag"]:
    check(f"marker {marker}", verify._marker_verdict(marker + ": "), True)
for marker in ["LOT", "REF", "P/N", "AWB", "(01)", "(10)", "(11)", "(17)", "Model No.", "PO#"]:
    check(f"not a marker {marker}", verify._marker_verdict(marker + ": "), False)
check("SNOW is no marker", verify._marker_verdict("SNOWDEN 12345"), None)

check("gs1 inline", verify.gs1("(01)00888912345678(11)240515(21)47120339(10)L2405A"),
      {"01": "00888912345678", "11": "240515", "21": "47120339", "10": "L2405A"})
check("gs1 spaced lines", verify.gs1("(01) 04987350392011\n(21) A8K03321"), {"01": "04987350392011", "21": "A8K03321"})
fixed = verify.gs1_fix({"sn": "04987350392011", "sn_marker": "(01)", "ref": "A8K03321"}, "(01) 04987350392011\n(11) 230812\n(21) A8K03321")
check("gs1: (01) value -> (21)", (fixed["sn"], fixed["sn_marker"], fixed["ref"], fixed["mfg_date"], fixed["year"]),
      ("A8K03321", "(21)", "", "230812", "2023"))
check("gs1: no (21) -> no SN", verify.gs1_fix({"sn": "23K1234", "sn_marker": "LOT"}, "(01)20884521151245(17)270630(10)23K1234")["sn"], "")
check("gs1: real (21) kept", verify.gs1_fix({"sn": "12948765", "sn_marker": "(21)"}, "(01)10885403801502(21)12948765")["sn"], "12948765")

check("split spaces", verify.split_sns("21A0011 21A0012 21A0013"), ["21A0011", "21A0012", "21A0013"])
check("split comma", verify.split_sns("23152345678,23152345679"), ["23152345678", "23152345679"])
check("spaced serial stays one", verify.split_sns("3601 2400 8755"), [])
check("different lengths stay one", verify.split_sns("ABC123456 X12345"), [])
check("glued list split by OCR", verify._split_by_ocr("21A001121A001221A0013", ["SN:21A0011 21A0012 21A0013"]), ["21A0011", "21A0012", "21A0013"])

check("look-alike O/0 found", verify._find("OB001I1L", ["SN: OB0O1I1L"]), (0, 2))
check("look-alike S/5 B/8 found", verify._find("1O0I2B8S5", ["SN 100I28855"]), (0, 2))
check("two real slips not found", verify._find("DE72514309", ["SN DE72519999"]), None)
view = (["SN: OB0O1I1L"], [None], None, [0.97])
check("confident OCR wins on O/0", verify._lookalike("OB001I1L", view, (0, 2))[0], "OB0O1I1L")
check("unsure OCR keeps AI, lowers confidence", verify._lookalike("OB001I1L", (view[0], [None], None, [0.6]), (0, 2))[::2], ("OB001I1L", 0.55))

K = ["main", "other", "none"]
base = {"photo": "tem", "kind": "main", "model": "X1", "ref": "", "text": ""}
check("AWB marker -> no SN", vision.normalize_result({**base, "sn": "1234567890", "sn_marker": "AWB"}, K)["sn"], "")
check("(10) marker -> no SN", vision.normalize_result({**base, "sn": "2308A1", "sn_marker": "(10)"}, K)["sn"], "")
r = vision.normalize_result({**base, "sn": "00888912345678", "sn_marker": "(01)", "ref": "L2405A",
                             "text": "(01)00888912345678(11)240515(21)47120339(10)L2405A"}, K)
check("(01) marker -> (21) from text", (r["sn"], r["sn_marker"], r["year"]), ("47120339", "(21)", "2024"))
optikon = "1x1 REF 111009\nSN SE0407\nEN R-EVO SMART E\n(01)38059308000047\n(11)280710(10)SE0407"
r = verify.gs1_fix({"sn": "SE0407", "sn_marker": "SN"}, optikon)
check("printed SN also used as (10) stays SN", (r["sn"], r.get("year", "")), ("SE0407", ""))
cart = "(11)260224(10)CD0445\n(01)08059308001853\nREF 181006\nS/N CD0445"
check("GTIN inside a longer (21) code is not a marked SN",
      verify._marked_anywhere("0805303003670", "(01)0805303003670\n(21)010805303003670"), False)
check("SN marked later in text, GS1 (10) first", verify._check_sn("CD0445", cart.split("\n"), None)[4], True)
check("code inside a longer (21) code is not marked", verify._check_sn("0805303003670", ["(21)010805303003670", "(01)0805303003670"], None)[4] is True, False)
check("tail of a longer code is not marked", verify._check_sn("5678", ["SN: 12345678"], None)[4] is True, False)
check("SN glued to its marker is marked", verify._check_sn("SE0407", ["SN-SE0407"], None)[4], True)
for t in ["REF 111009\nSN SE 0407\n(01)38059308000047(10)SE0407", "SN SE04O7\n(10)SE0407", "(10)SE0407 SN SE0407", "SN\nSE0407\n(10)SE0407"]:
    check(f"printed SN repeated as (10) stays: {t.splitlines()[0]}", verify.gs1_fix({"sn": "SE0407", "sn_marker": "SN"}, t)["sn"], "SE0407")
check("(01) glued to the GTIN is no SN", verify.gs1_fix({"sn": "0108059308000658", "sn_marker": "S/N"}, "(01)08059308000658\n(10)OF511105")["sn"], "")
check("(01)+GTIN read with a slip is no SN", verify.gs1_fix({"sn": "01108059308000870", "sn_marker": "SN"}, "(01)08059308000870")["sn"], "")
check("value read only inside a garbled code is not marked", verify._check_sn("00511280", ["(1)108059308000764", "(11251125F10J0F511280"], True)[4], None)
check("whole-code match: spaced serial", verify._find("SE0407", ["SN SE 0407"]), (0, 2))
check("whole-code match: no hit inside a longer code", verify._find("YC200", ["Model: YC-2000"]), None)
r = vision.normalize_result({**base, "sn": "23152345678, 23152345679", "sn_marker": "S/N"}, K)
check("multi SN", (r["sn"], r["sn_list"]), ("23152345678", ["23152345678", "23152345679"]))
r = vision.normalize_result({**base, "sn": "21A0011", "sn_list": ["21A0011", "21A0012"], "sn_marker": "SN"}, K)
check("multi SN from sn_list", r["sn_list"], ["21A0011", "21A0012"])
r = vision.normalize_result({**base, "sn": "3601 2400 8755", "sn_marker": "SN"}, K)
check("spaced SN one value", (r["sn"], r["sn_list"]), ("360124008755", []))

for value, want in [("MADE IN FINLAND", "Phần Lan"), ("Made in Australia", "Úc"), ("Made in Mexico", "Mexico"), ("日本製", "Nhật Bản"),
                    ("Made in the USA", "Mỹ"), ("Hoa Kỳ", "Mỹ"), ("nhật bản", "Nhật Bản"), ("대한민국", "Hàn Quốc"),
                    ("Netherlands", "Hà Lan"), ("Czech Republic", "Séc"), ("Ireland", "Ireland"), ("Atlantis", "Atlantis")]:
    check(f"country {value}", vision._normalize_country(value), want)

print(f"{ok}/{n}")
sys.exit(0 if ok == n else 1)
