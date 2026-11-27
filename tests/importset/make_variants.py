"""Tricky request layouts for the importer (expectations live in expect.json)."""
import os
from docx import Document
from docx.enum.text import WD_BREAK

OUT = os.path.dirname(os.path.abspath(__file__)) + "/"


def table(doc, rows):
    t = doc.add_table(rows=0, cols=max(len(r) for r in rows))
    t.style = "Table Grid"
    for r in rows:
        cells = t.add_row().cells
        for c, v in zip(cells, r):
            parts = v.split("\n")
            c.text = parts[0]
            for extra in parts[1:]:
                c.add_paragraph(extra)
    return t


def setcell(cell, v):
    parts = v.split("\n")
    cell.text = parts[0]
    for extra in parts[1:]:
        cell.add_paragraph(extra)


# V01 merged cells: vertical STT merge, horizontal name+model merge, vertical qty merge
d = Document()
d.add_paragraph("DANH MỤC THIẾT BỊ ĐỀ NGHỊ GIÁM ĐỊNH")
t = table(d, [["STT", "Tên thiết bị", "Model", "Hãng/Nước", "ĐVT", "Số lượng"],
              ["1", "Máy thở chức năng cao", "SV300", "Mindray/Trung Quốc", "Máy", "02"],
              ["", "Bình làm ẩm", "", "", "Cái", "01"],
              ["", "Van thở ra", "", "", "Cái", "02"],
              ["", "", "", "", "Bộ", "01"],
              ["2", "Monitor theo dõi bệnh nhân", "uMEC12", "Mindray/Trung Quốc", "Cái", "03"],
              ["", "Cáp đo SpO2", "", "", "Sợi", ""],
              ["", "Bao đo huyết áp", "", "", "Cái", ""]])
r = t.rows
stt1 = r[1].cells[0].merge(r[4].cells[0]); setcell(stt1, "1")
m = r[4].cells[1].merge(r[4].cells[2]); setcell(m, "Máy nén khí y tế (Model: AC-1)")
q = r[5].cells[5].merge(r[7].cells[5]); setcell(q, "03")
d.save(OUT + "V01_merged.docx")

# V02 quantities in words / unusual units / model number before qty
d = Document()
for p in ["YÊU CẦU GIÁM ĐỊNH",
          "Danh mục 1: Máy hút dịch chạy điện, Model: DF-760, Hãng: Doctor's Friend, Xuất xứ: Đài Loan.",
          "Số lượng: 02 (hai) cái",
          "Cấu hình cung cấp cho mỗi máy gồm:",
          "Bình chứa dịch 2 lít: hai (02) bình",
          "Ống hút silicon: 02 ống",
          "Bộ lọc khuẩn: 01 (một) hộp",
          "Dây nguồn: một chiếc",
          "Chân đẩy có bánh xe: 01 chiếc",
          "Máy in nhiệt, Model: 898 MD, 01 cái",
          "Ắc quy dự phòng 12V: 02 bình",
          "Thông số kỹ thuật:", "Lưu lượng hút: 60 lít/phút", "Áp lực hút tối đa: 90 kPa"]:
    d.add_paragraph(p)
d.save(OUT + "V02_qty_words.docx")

# V03 Word auto-numbering (no literal bullets) and a)/b) markers
d = Document()
d.add_paragraph("Danh mục 7: Máy siêu âm Doppler màu, Model: Arietta 65, Hãng: Fujifilm, Nước: Nhật Bản; Số lượng: 01 hệ thống")
d.add_paragraph("Cấu hình gồm:")
d.add_paragraph("Máy chính: 01 cái", style="List Number")
d.add_paragraph("Đầu dò: 03 cái, gồm:", style="List Number")
for s in ["Đầu dò convex C25: 01 cái", "Đầu dò linear L55: 01 cái", "Đầu dò tim S31: 01 cái"]:
    d.add_paragraph(s, style="List Bullet 2")
d.add_paragraph("Bộ máy tính: 02 bộ, mỗi bộ gồm:", style="List Number")
for s in ["Case máy tính: 01 cái", "Màn hình 24 inch: 01 cái"]:
    d.add_paragraph(s, style="List Bullet 2")
d.add_paragraph("Bộ phụ kiện gồm:", style="List Number")
for s in ["a) Dây nguồn: 01 sợi", "b) Túi đựng đầu dò: 03 cái"]:
    d.add_paragraph(s)
d.add_paragraph("Máy in màu: 01 cái", style="List Number")
d.save(OUT + "V03_list_numbering.docx")

# V04 table split across pages, continuation without header
d = Document()
d.add_paragraph("DANH MỤC HÀNG HÓA")
table(d, [["STT", "Tên hàng hóa", "Ký mã hiệu", "Hãng SX", "Xuất xứ", "ĐVT", "Số lượng"],
          ["1", "Máy điện tim 6 kênh", "ECG-1250", "Nihon Kohden", "Nhật Bản", "Máy", "02"],
          ["1.1", "Cáp điện tim 10 đạo trình", "", "", "", "Sợi", "01"],
          ["1.2", "Điện cực ngực", "", "", "", "Bộ", "01"]])
d.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
table(d, [["1.3", "Giấy in nhiệt", "", "", "", "Cuộn", "10"],
          ["2", "Máy đo SpO2 cầm tay", "PM-60", "Mindray", "Trung Quốc", "Cái", "05"],
          ["2.1", "Đầu đo SpO2 người lớn", "", "", "", "Cái", "01"],
          ["2.2", "Pin sạc", "", "", "", "Viên", "02"]])
d.save(OUT + "V04_split_table.docx")

# V05 title row before header, repeated header, notes + total rows
d = Document()
table(d, [["DANH MỤC THIẾT BỊ ĐỀ NGHỊ GIÁM ĐỊNH", "Phụ lục 01", "", ""],
          ["STT", "Tên thiết bị, cấu hình", "Đơn vị tính", "Số lượng"],
          ["1", "Bơm tiêm điện TE-SS700, Terumo, Nhật Bản", "Cái", "04"],
          ["1.1", "Kẹp gắn cột truyền", "Cái", "01"],
          ["STT", "Tên thiết bị, cấu hình", "Đơn vị tính", "Số lượng"],
          ["2", "Máy truyền dịch TE-LM700, Terumo, Nhật Bản", "Cái", "03"],
          ["2.1", "Dây nguồn", "Sợi", "01"],
          ["", "Ghi chú: Số lượng phụ kiện tính cho 01 máy", "", ""],
          ["", "Tổng cộng", "", "07"]])
d.save(OUT + "V05_title_repeat_notes.docx")

# V06 several devices in one row / quantity with unit in qty column
d = Document()
d.add_paragraph("DANH MỤC")
table(d, [["STT", "Tên hàng hóa", "Model", "Hãng, nước", "Số lượng"],
          ["3", "Máy hút dịch 1 bình\nMáy hút dịch 2 bình", "DF-650\nDF-760", "Doctor's Friend, Đài Loan", "01\n02"],
          ["4", "Đèn đặt nội khí quản gồm: cán đèn 02 cái, lưỡi đèn 04 cái", "MAC", "Riester, Đức", "01 bộ"],
          ["5", "Ống nghe y tế", "Classic III", "3M Littmann, Mỹ", "10 chiếc"]])
d.save(OUT + "V06_multi_row.docx")

# V07 STT formats
d = Document()
table(d, [["STT", "Tên thiết bị", "ĐVT", "SL"],
          ["I", "THIẾT BỊ PHÒNG MỔ", "", ""],
          ["1.1", "Bàn mổ đa năng điện thủy lực, Model: OT-700, Hãng: Mizuho, Nhật Bản", "Cái", "01"],
          ["1.2", "Đèn mổ treo trần LED, Model: iLED 7, Hãng: Trumpf, Đức", "Bộ", "02"],
          ["II", "THIẾT BỊ HỒI SỨC", "", ""],
          ["a)", "Máy sốc tim, Model: TEC-5631, Hãng: Nihon Kohden, Nhật Bản", "Máy", "01"],
          ["-", "Bản cực sốc người lớn", "Bộ", "01"],
          ["-", "Pin sạc", "Cái", "01"],
          ["b)", "Máy theo dõi bệnh nhân 5 thông số, Model: BSM-3562, Hãng: Nihon Kohden, Nhật Bản", "Máy", "02"],
          ["12A", "Bộ dụng cụ đặt nội khí quản, Model: KIT-5, Hãng: Heine, Đức", "Hộp", "01"],
          ["013", "Xe đẩy dụng cụ inox, Model: XD-3, Hãng: Hoàng Long, Việt Nam", "Chiếc", "02"]])
d.save(OUT + "V07_stt_formats.docx")

# V08 spec table lists components with quantities
d = Document()
d.add_paragraph("Danh mục 5: Hệ thống nội soi tiêu hóa, Model: EVIS X1, Hãng: Olympus, Xuất xứ: Nhật Bản, Số lượng: 01 hệ thống")
table(d, [["STT", "Nội dung yêu cầu", "Nội dung đáp ứng"],
          ["I", "CẤU HÌNH", "CẤU HÌNH"],
          ["1", "Bộ xử lý hình ảnh: 01 cái", "Bộ xử lý hình ảnh CV-1500: 01 cái"],
          ["2", "Ống soi dạ dày: 02 cái", "Ống soi dạ dày GIF-EZ1500: 02 cái"],
          ["3", "Màn hình y khoa: 01 cái", "Màn hình y khoa 32 inch OEV321UH: 01 cái"],
          ["II", "THÔNG SỐ KỸ THUẬT", "THÔNG SỐ KỸ THUẬT"],
          ["1", "Bộ xử lý hình ảnh", "Bộ xử lý hình ảnh CV-1500"],
          ["", "Bao gồm: Bàn phím: 01 cái", "Bao gồm: Bàn phím chuyên dụng: 01 cái"],
          ["", "Nguồn sáng tích hợp", "Nguồn sáng LED tích hợp: 01 bộ"],
          ["2", "Ống soi dạ dày", "Ống soi dạ dày GIF-EZ1500"],
          ["", "Kênh dụng cụ: ≥ 2.8 mm", "Kênh dụng cụ: 2.8 mm"],
          ["", "Chiều dài làm việc: 1030 mm", "Chiều dài làm việc: 1030 mm"],
          ["III", "YÊU CẦU KHÁC", "YÊU CẦU KHÁC"],
          ["", "Bảo hành: 24 tháng", "Bảo hành: 24 tháng"]])
d.save(OUT + "V08_spec_components.docx")

# V09 summary + detail tables; same device at two STTs (must stay separate)
d = Document()
d.add_paragraph("BẢNG TỔNG HỢP")
table(d, [["STT", "Tên thiết bị", "Model", "Hãng SX", "Nước SX", "Số lượng"],
          ["1", "Máy X-quang di động", "MobileDaRt Evolution MX8", "Shimadzu", "Nhật Bản", "01"],
          ["2", "Monitor theo dõi bệnh nhân", "BSM-3562", "Nihon Kohden", "Nhật Bản", "03"],
          ["3", "Monitor theo dõi bệnh nhân", "BSM-3562", "Nihon Kohden", "Nhật Bản", "02"]])
for p in ["CẤU HÌNH CHI TIẾT",
          "1. Máy X-quang di động Shimadzu (Model MobileDaRt Evolution MX8)",
          "- Máy chính: 01 cái", "- Tấm nhận ảnh FPD 35x43 cm: 01 tấm", "- Áo chì: 02 cái",
          "2. Monitor theo dõi bệnh nhân (khoa Hồi sức)",
          "- Cáp điện tim 3 đạo trình: 01 sợi", "- Bao đo huyết áp: 01 cái",
          "3. Monitor theo dõi bệnh nhân (khoa Cấp cứu)",
          "- Cáp điện tim 5 đạo trình: 01 sợi", "- Bao đo huyết áp: 02 cái",
          "THÔNG SỐ KỸ THUẬT",
          "Máy X-quang di động: công suất 32 kW", "Tấm nhận ảnh: kích thước 35x43 cm"]:
    d.add_paragraph(p)
d.save(OUT + "V09_dup_summary.docx")

# V10 two-row merged header (offer column only named in 2nd header row), offer differs from request
d = Document()
d.add_paragraph("BẢNG CHÀO ĐÁP ỨNG KỸ THUẬT")
t = table(d, [["STT", "Nội dung", "", "Ghi chú"],
              ["", "Yêu cầu E-HSMT", "Đáp ứng E-HSDT", ""],
              ["9", "Máy siêu âm tổng quát\nSố lượng: 01 máy", "Máy siêu âm tổng quát\nModel: Vivid T8\nHãng: GE Healthcare\nXuất xứ: Trung Quốc\nSố lượng: 01 máy", ""],
              ["", "Cấu hình:", "Cấu hình cung cấp:", ""],
              ["", "Đầu dò convex: 02 cái", "Đầu dò convex C1-6: 03 cái", ""],
              ["", "Đầu dò tim: 01 cái", "Đầu dò tim 3Sc: 01 cái", ""],
              ["", "Máy in nhiệt: 01 cái", "Máy in nhiệt Sony UP-X898MD: 02 cái", ""]])
h = t.rows[0].cells[1].merge(t.rows[0].cells[2]); setcell(h, "Nội dung")
d.save(OUT + "V10_two_row_header.docx")
print("ok")
