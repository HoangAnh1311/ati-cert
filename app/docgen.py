import copy
import re
import unicodedata
from collections import Counter
from io import BytesIO

from docx import Document
from docx.oxml.ns import qn

from . import config, vision

FIELD_ORDER = ["model", "sn", "year", "maker", "country"]

DEFAULT_INFO = {
    "so": "",
    "ngay": "",
    "don_vi": "",
    "ten_hang": "Thiết bị Y tế",
    "noi_dung": "Số lượng, chủng loại, hãng, nước sản xuất, năm sản xuất, tình trạng",
    "cong_ty_yc": "",
    "bao_bi": "Carton kín, nẹp đai nhựa. Ngoài bao bì có nhãn ghi ký mã hiệu hàng hóa. Bên trong hàng được bọc PE hoặc đựng trong hộp carton nhỏ. Bao bì nguyên vẹn.",
    "tinh_trang": "Hàng thực tế kiểm tra đều mới, chưa qua sử dụng và có tình trạng bình thường.",
    "de_muc_kq": "Số lượng, chủng loại, hãng, nước sản xuất, năm sản xuất:",
    "dia_diem": "",
    "thoi_gian": "",
    "gdv": "",
    "giam_doc": "",
}


