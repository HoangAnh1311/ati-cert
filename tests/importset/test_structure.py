"""Offline unit checks of the structural rules: quantity parsing, row numbers, text extraction, table layout and
the catalog never overriding what the document says."""
import json, os, sys, tempfile
from io import BytesIO
from docx import Document
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
os.environ.setdefault("GSKT_DATA_DIR", tempfile.mkdtemp(prefix="gskt-test-"))
from app import request_import as ri

ok = total = 0


def check(what, got, want):
    global ok, total
    total += 1
    if got == want:
        ok += 1
    else:
        print(f"ERR {what}: {got!r}, expected {want!r}")


def lines(name):
    return ri.docx_lines(open(os.path.join(HERE, name), "rb").read())


def technical_sections():
    doc = Document()
    table = doc.add_table(rows=0, cols=4)
    for row in [
        ("Stt", "Nội dung yêu cầu của E-HSMT", "Nội dung E-HSDT", "Tài liệu tham chiếu"),
        ("II", "Yêu cầu cấu hình", "Đáp ứng Yêu cầu cấu hình", ""),
        ("", "Hộp", "Hộp: 1 Bộ, bao gồm: / Nắp hộp: 1 cái", ""),
        ("III", "Yêu cầu kỹ thuật", "Đáp ứng Yêu cầu kỹ thuật", ""),
        ("", "Hộp", "Hộp, bao gồm: / Nắp hộp bằng thép", ""),
        ("IV", "Yêu cầu khác", "Đáp ứng Yêu cầu khác", ""),
    ]:
        for cell, text in zip(table.add_row().cells, row):
            cell.text = text
    buf = BytesIO()
    doc.save(buf)
    return ri.docx_lines(buf.getvalue())


check("E-HSDT: technical section repeats delivered items, not a second set",
      [line["spec"] for line in technical_sections()], [False, False, False, True, True, False])


for text, want in [
    ("Máy in nhiệt, Model: 898 MD, 01 cái", (1.0, "cái")),
    ("Bộ lọc khuẩn: 01 (một) hộp", (1.0, "hộp")),
    ("Bình chứa dịch 2 lít: hai (02) bình", (2.0, "bình")),
    ("Dây nguồn: một chiếc", (1.0, "chiếc")),
    ("Số lượng: 02 Hệ thống", (2.0, "hệ thống")),
    ("RAM 8GB DDR5: 02 thanh", (2.0, "thanh")),
    ("Đèn gồm: cán đèn 02 cái, lưỡi đèn 04 cái", (2.0, "cái")),
    ("Bảo hành: 24 tháng", None),
    ("Kênh dụng cụ: 2.8 mm", None),
    ("Lưu lượng hút: 60 lít/phút", None),
    ("Model: 300 MD", None),
]:
    check(f"_read_qty({text})", ri._read_qty(text), want)

for stt, want in [("013", "13"), ("12A", "12A"), ("a)", "a"), ("1.2.", "1.2"), ("STT", ""), ("-", ""), ("II", "")]:
    check(f"_norm_stt({stt})", ri._norm_stt(stt), want)
for stt, want in [("12", 1), ("12A", 1), ("013", 1), ("1.2", 2), ("a)", 0)]:
    check(f"_depth({stt})", ri._depth(stt), want)
check("_title", ri._title("SINH HIỂN VI KHÁM MẮT RS-5000"), "Sinh hiển vi khám mắt RS-5000")
check("_title mixed", ri._title("Máy siêu âm GE"), "Máy siêu âm GE")
check("to_item units", ri.to_item({"ten_hang": "X", "don_vi": "Hệ  Thống", "phu_kien": [{"ten": "A", "don_vi": "Cái"}]})["phu_kien"][0]["don_vi"], "cái")

check("labels", ri._labels("Máy hút dịch, Model: DF-760, Hãng: Doctor's Friend, Xuất xứ: Đài Loan."),
      [("model", "DF-760", ""), ("hang", "Doctor's Friend", ""), ("nuoc", "Đài Loan", "")])
check("labels qualifier/owner", ri._labels("- Model/ Ký mã hiệu (bộ ghi): EP830-12 / - Hãng, nước chủ sở hữu (bộ ghi): AMEDTEC, Đức"),
      [("model", "EP830-12", "bộ ghi")])
check("labels maker+country", ri._labels("Bàn mổ, Model: OT-700, Hãng: Mizuho, Nhật Bản"),
      [("model", "OT-700", ""), ("hang", "Mizuho", ""), ("nuoc", "Nhật Bản", "")])

l10 = lines("V10_two_row_header.docx")
row9 = next(l for l in l10 if l["stt"] == "9")
check("two-row header picks offer column", "Yêu cầu" not in row9["offer"] and "Vivid T8" in row9["offer"] and row9["offer"].count("Máy siêu âm") == 1, True)
l05 = lines("V05_title_repeat_notes.docx")
check("header after title row", [l["qty"] for l in l05 if l["stt"] in ("1", "2")], [(4.0, "cái"), (3.0, "cái")])
check("repeated header row", sum(l["kind"] == "header" for l in l05), 2)
l04 = lines("V04_split_table.docx")
check("continuation table keeps columns", [(l["offer"], l["qty"]) for l in l04 if l["stt"] in ("1.3", "2")],
      [("Giấy in nhiệt", (10.0, "cuộn")), ("Máy đo SpO2 cầm tay", (5.0, "cái"))])
l01 = lines("V01_merged.docx")
check("gridSpan row keeps qty column", next(l["qty"] for l in l01 if "AC-1" in l["offer"]), (1.0, "bộ"))
check("model/maker columns", next(l["cols"] for l in l01 if l["stt"] == "1"), {"model": "SV300", "maker": "Mindray/Trung Quốc", "country": "Mindray/Trung Quốc", "joint": "1"})
l03 = lines("V03_list_numbering.docx")
check("auto-numbered list", [(l["stt"], l["offer"][:12], l["depth"]) for l in l03[2:5]],
      [("1.", "Máy chính: 0", 1), ("2.", "Đầu dò: 03 c", 1), ("", "- Đầu dò con", 2)])
l06 = lines("V06_multi_row.docx")
check("qty cell with unit", [l["qty"] for l in l06 if l["stt"] in ("4", "5")], [(1.0, "bộ"), (10.0, "chiếc")])
check("multi-device qty cell", next(l["qtys"] for l in l06 if l["stt"] == "3"), [(1.0, "cái"), (2.0, "cái")])

# A maker that is a country falls back to the brand.
out = ri._clean({"danh_muc": [{"stt": "", "ten_hang": "Máy A", "model": "", "nhan_hieu": "Rexxam", "hang_sx": "Nhật Bản", "nuoc_sx": "", "so_luong": 1, "phu_kien": []}]}, [])
check("country in maker", (out["danh_muc"][0]["hang_sx"], out["danh_muc"][0]["nuoc_sx"]), ("Rexxam", "Nhật Bản"))

# The catalog fills only what the document leaves blank, with a warning; document values win.
try:
    from app import main
except Exception as exc:
    print(f"   skipping catalog check: {exc}")
else:
    main.load_catalog = lambda: [{"key": "M1", "model": "M1", "ten_hang": "Máy", "phu_kien": [
        {"ten": "Bàn đặt máy", "co_tem": True, "model": "CAT-1", "hang": "Catalog Corp", "nuoc": "Hàn Quốc"},
        {"ten": "Bộ nguồn", "co_tem": True, "model": "PSU-9", "hang": "Catalog Corp", "nuoc": ""}]}]
    item = ri.to_item({"ten_hang": "Máy", "model": "M1", "phu_kien": [
        {"ten": "Bàn đặt máy", "co_tem": False, "model": "HD-40", "hang": "Beijing Hongdee", "nuoc": ""},
        {"ten": "Bộ nguồn", "co_tem": False}]})
    warnings = []
    item, key = main.enrich_from_catalog(item, warnings)
    table, psu = item["phu_kien"]
    check("catalog keeps document values", (table["co_tem"], table["model"], table["hang"], table["nuoc"]), (True, "HD-40", "Beijing Hongdee", "Hàn Quốc"))
    check("catalog fills blanks", (psu["model"], psu["hang"]), ("PSU-9", "Catalog Corp"))
    check("catalog warns", len(warnings), 2)
    check("no private keys", any("_doc" in a for a in item["phu_kien"]), False)

print(f"{ok}/{total}")
sys.exit(0 if ok == total else 1)
