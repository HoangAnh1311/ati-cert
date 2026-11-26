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

