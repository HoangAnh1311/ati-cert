"""Synthetic request documents in layouts the prompt has never seen, with the expected result."""
import json
import os
from docx import Document

def table(doc, rows):
    t = doc.add_table(rows=0, cols=len(rows[0]))
    for r in rows:
        cells = t.add_row().cells
        for c, v in zip(cells, r):
            parts = v.split("\n")
            c.text = parts[0]
            for extra in parts[1:]:
                c.add_paragraph(extra)

HERE = os.path.dirname(os.path.abspath(__file__))
expect = {}

d = Document()
for p in ["CÔNG TY TNHH ABC", "YÊU CẦU GIÁM ĐỊNH HÀNG HÓA", "Danh mục 12: Hệ thống monitor theo dõi bệnh nhân trung tâm",
          "Model: CNS-6201; Hãng sản xuất: Nihon Kohden; Xuất xứ: Nhật Bản", "Số lượng: 01 hệ thống", "Cấu hình cung cấp bao gồm:",
          "Màn hình trung tâm: 01 cái", "Trạm theo dõi bệnh nhân: 04 trạm, mỗi trạm bao gồm:", "- Máy monitor BSM-3562: 01 cái",
          "- Cáp đo SpO2: 02 sợi", "- Bao đo huyết áp người lớn: 03 cái", "Máy in nhiệt: 01 cái", "Bộ lưu điện UPS: 01 bộ",
          "Thông số kỹ thuật:", "Màn hình: 21.5 inch, cảm ứng", "Pin lithium: thời gian dùng 4 giờ", "Bảo hành: 24 tháng"]:
    d.add_paragraph(p)
d.save(HERE + "/A_paragraphs.docx")
expect["A_paragraphs.docx"] = {"groups": [{"units": 1, "model": "CNS-6201", "acc": [
    ["Màn hình trung tâm", 1, False], ["Trạm theo dõi bệnh nhân", 4, False], ["Máy monitor", 4, True],
    ["Cáp đo SpO2", 8, True], ["Bao đo huyết áp", 12, True], ["Máy in nhiệt", 1, False], ["Bộ lưu điện", 1, False]]}],
    "absent": ["Pin lithium", "21.5 inch", "Bảo hành"]}

