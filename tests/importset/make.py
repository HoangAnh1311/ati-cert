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

d = Document()
d.add_paragraph("DANH MỤC HÀNG HÓA ĐỀ NGHỊ GIÁM ĐỊNH")
table(d, [["STT", "Tên hàng hóa, cấu hình", "ĐVT", "Số lượng"],
          ["1", "Máy siêu âm tổng quát LOGIQ P9 (GE Healthcare, Hàn Quốc)", "Máy", "02"],
          ["1.1", "Đầu dò convex C1-5", "Cái", "01"],
          ["1.2", "Đầu dò linear L3-12", "Cái", "01"],
          ["1.3", "Máy in nhiệt đen trắng UP-X898MD", "Cái", "01"],
          ["2", "Máy điện tim 12 kênh ECG-2350 (Nihon Kohden, Nhật Bản)", "Máy", "01"],
          ["2.1", "Cáp điện tim 10 đạo trình", "Sợi", "01"],
          ["2.2", "Điện cực ngực", "Cái", "06"],
          ["2.3", "Giấy in nhiệt", "Cuộn", "10"]])
d.save(HERE + "/B_qty_column.docx")
expect["B_qty_column.docx"] = {"groups": [
    {"units": 2, "model": "LOGIQ P9", "acc": [["Đầu dò convex", 1, False], ["Đầu dò linear", 1, False], ["Máy in nhiệt", 1, False]]},
    {"units": 1, "model": "ECG-2350", "acc": [["Cáp điện tim", 1, False], ["Điện cực ngực", 6, False], ["Giấy in nhiệt", 10, False]]}],
    "absent": []}

d = Document()
d.add_paragraph("BẢNG ĐÁP ỨNG CẤU HÌNH")
table(d, [["STT", "Yêu cầu của HSMT", "Đáp ứng của nhà thầu"],
          ["5", "Bộ dụng cụ phẫu thuật nội soi\nSố lượng: 03 bộ", "Bộ dụng cụ phẫu thuật nội soi ổ bụng\nModel: 26003\nHãng: Karl Storz\nXuất xứ: Đức"],
          ["", "Cấu hình:", "Cấu hình cung cấp:"],
          ["", "Optic 30 độ: 01 cái", "Optic 30 độ 10mm: 01 cái"],
          ["", "Bộ trocar: 02 bộ, mỗi bộ gồm", "Bộ trocar: 02 bộ, mỗi bộ gồm:\n- Vỏ trocar: 01 cái\n- Nòng trocar: 01 cái\n- Van silicon: 05 cái"],
          ["", "Hộp hấp tiệt trùng: 01 cái", "Hộp hấp tiệt trùng: 01 cái (đi kèm)"],
          ["", "Thông số kỹ thuật:", "Thông số kỹ thuật:"],
          ["", "Optic góc nhìn 30 độ", "Optic góc nhìn 30 độ, đường kính 10 mm"],
          ["", "Camera độ phân giải ≥ Full HD", "Camera độ phân giải 4K"]])
d.save(HERE + "/C_nested_cell.docx")
expect["C_nested_cell.docx"] = {"groups": [{"units": 3, "model": "26003", "acc": [
    ["Optic 30", 1, False], ["Bộ trocar", 2, False], ["Vỏ trocar", 2, True], ["Nòng trocar", 2, True],
    ["Van silicon", 10, True], ["Hộp hấp", 1, False]]}], "absent": ["Camera", "góc nhìn"]}

d = Document()
d.add_paragraph("DANH MỤC CẤU HÌNH ĐỀ NGHỊ GIÁM ĐỊNH")
table(d, [["STT", "Danh mục cấu hình", "Ghi chú"],
          ["1", "Máy soi cổ tử cung AC-5000 (Alltion, Trung Quốc) – Số lượng: 04 máy", ""],
          ["1.1", "Thân máy chính kèm camera tích hợp: 01 bộ", ""],
          ["1.2", "Màn hình LG 27U711B-B: 01 chiếc", "Mua ngoài"],
          ["1.3", "Bộ máy vi tính: 01 bộ", "Mua ngoài"],
          ["1.3.1", "CPU Intel i3 14100: 01 cái", ""],
          ["1.3.2", "RAM 8GB DDR5: 02 thanh", ""],
          ["1.3.3", "Ổ cứng SSD 512GB: 01 cái", ""],
          ["1.4", "Màn hình 22 inch Dell E2225HM: 01 cái", ""],
          ["1.5", "Bộ phụ kiện vệ sinh, gồm:", ""],
          ["", "- Khăn lau ống kính: 05 cái", ""],
          ["", "- Dung dịch vệ sinh: 01 chai", ""]])
d.save(HERE + "/D_sub_components.docx")
expect["D_sub_components.docx"] = {"groups": [{"units": 4, "model": "AC-5000", "acc": [
    ["Thân máy chính", 1, False], ["Màn hình LG", 1, False], ["Bộ máy vi tính", 1, False], ["CPU Intel", 1, True],
    ["RAM 8GB", 2, True], ["Ổ cứng SSD", 1, True], ["Màn hình 22", 1, False], ["Bộ phụ kiện vệ sinh", 1, False],
    ["Khăn lau", 5, True], ["Dung dịch vệ sinh", 1, True]]}], "absent": []}
