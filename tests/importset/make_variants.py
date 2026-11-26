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

