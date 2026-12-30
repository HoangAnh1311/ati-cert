"""Configuration labels: photo evidence, plain text, HTML and in-memory Word round trips."""
import copy
import unittest
from io import BytesIO

from docx import Document
from lxml import html

from app import cert_writer, docgen, fill


def draft(label, lines=()):
    return {"machines": [{"stt": "1", "title": "Máy thử", "qty": {"raw": "01 máy"},
                           "children": [{"text": "Đầu dò", "lines": list(lines), "label": label,
                                         "qty": {"raw": "01 cái"}}]}]}


def photos(*codes):
    return [{"id": str(i), "filename": f"IMG_{i:04}.jpg", "ai": {"photo": "khong_sn"}, "barcode": code}
            for i, code in enumerate(codes)]


def roundtrip(data):
    # Use a minimal in-memory template so the public tests need no private certificate.
    template = Document()
    template.add_table(rows=1, cols=2)
    result = template.add_table(rows=2, cols=3)
    for cell, title in zip(result.rows[0].cells, ("STT", "Tên hàng, chủng loại", "Số lượng")):
        cell.text = title
    buf = BytesIO()
    template.save(buf)
    raw = cert_writer.build(data, template=buf.getvalue())
    part = cert_writer.read_final(raw)["machines"][0]["children"][0]
    return part["label"], Document(BytesIO(raw)).tables[1].rows[2].cells[1].text.splitlines()[1:]


class ConfigCodes(unittest.TestCase):
    def assert_codes(self, label, expected, lines=()):
        data = draft(label, lines)
        original = copy.deepcopy(data)
        self.assertEqual(fill.label_lines(label, {}), expected)
        page = html.fromstring(cert_writer.preview_html(data))
        preview = page.xpath('//tr[contains(@class,"node")]/td[@class="name"]/div')
        self.assertEqual([line.text_content() for line in preview[1:]], expected)
        back, word = roundtrip(data)
        self.assertEqual(word, expected)
        self.assertEqual(fill.label_lines(back, {}), expected)
        self.assertEqual(data, original)
        return back

    def test_no_serial_and_partial_labels(self):
        for code, expected in [
            ({"ref": "RX100", "lot": "LT900", "year": "2024"}, ["REF: RX100", "LOT: LT900", "Năm sản xuất: 2024"]),
            ({"ref": "RX100"}, ["REF: RX100"]),
            ({"lot": "LT900"}, ["LOT: LT900"]),
            ({"year": "2024"}, ["Năm sản xuất: 2024"]),
        ]:
            with self.subTest(code=code):
                row = {"qty": {"n": 30}}
                label = fill.row_fields(photos(code), row, row)
                self.assertFalse(label["flags"])
                self.assertNotIn("sn", self.assert_codes(label, expected))

    def test_shared_lot_and_close_but_proven_refs(self):
        label = fill.row_fields(photos({"ref": "RX101", "lot": "LT900"}, {"ref": "RX102", "lot": "LT900"}), {}, {})
        self.assert_codes(label, ["LOT: LT900", "REF: RX101; RX102"], ["REF: RX102; RX101"])

    def test_shared_ref(self):
        label = fill.row_fields(photos({"ref": "RX101", "lot": "LT900"}, {"ref": "RX101", "lot": "LT901"}), {}, {})
        self.assert_codes(label, ["REF: RX101", "LOT: LT900; LT901"])

    def test_multiple_symbols_in_one_photo(self):
        label = fill.row_fields(photos({"items": [{"ref": "RX101", "lot": "LT902"}, {"ref": "RX102", "lot": "LT901"}]}), {}, {})
        self.assert_codes(label, ["LOT: LT902", "REF: RX101", "LOT: LT901", "REF: RX102"])

    def test_one_serial_on_two_lots_in_one_photo(self):
        label = fill.row_fields(photos({"items": [{"ref": "RX101", "lot": lot, "sn": "M1001"}
                                                   for lot in ("LT902", "LT901")]}), {}, {})
        self.assert_codes(label, ["REF: RX101", "LOT: LT902", "SN: M1001", "LOT: LT901", "SN: M1001"])

    def test_parallel_lists_are_not_pairs(self):
        self.assertEqual(fill.identifier_lines({"ref": "RX101; RX102", "sn": ["M1001", "M1002"]}),
                         [("SN", "M1001; M1002"), ("REF", "RX101; RX102")])
        expected = ["REF: RX101; RX102", "LOT: LT902; LT901"]
        self.assert_codes({"ref": "RX101; RX102", "lot": ["LT902", "LT901"]}, expected)
        label = fill.row_fields(photos({"ref": ["RX101", "RX102"], "lot": ["LT902", "LT901"]}), {}, {})
        self.assert_codes(label, expected)

    def test_partial_pairing_does_not_link_loose_codes(self):
        label = {"pairs": [{"ref": "RX101"}, {"lot": ["LT901"]}, {"ref": "RX102", "lot": ["LT902"], "sn": ["M1001"]}]}
        self.assert_codes(label, ["REF: RX101", "LOT: LT901", "LOT: LT902", "REF: RX102", "SN: M1001"])

    def test_serial_groups(self):
        for ref, lot, expected in [
            ("RX102", "LT901", ["LOT: LT900", "REF: RX101", "SN: M1001; M1002", "LOT: LT901", "REF: RX102", "SN: M1003"]),
            ("RX101", "LT901", ["REF: RX101", "LOT: LT900", "SN: M1001; M1002", "LOT: LT901", "SN: M1003"]),
            ("RX102", "LT900", ["LOT: LT900", "REF: RX101", "SN: M1001; M1002", "REF: RX102", "SN: M1003"]),
        ]:
            with self.subTest(ref=ref, lot=lot):
                label = fill.row_fields(photos({"ref": "RX101", "lot": "LT900", "sn": "M1001"},
                                               {"ref": "RX101", "lot": "LT900", "sn": "M1002"},
                                               {"ref": ref, "lot": lot, "sn": "M1003"}), {}, {})
                self.assert_codes(label, expected)

    def test_appendix_threshold_counts_unique_serials_across_groups(self):
        for n in (29, 30, 31):
            with self.subTest(n=n):
                sns = [f"M{i:04}" for i in range(n)]
                pairs = [{"ref": "RX101", "lot": ["LT900"], "sn": sns[:15]},
                         {"ref": "RX102", "lot": ["LT901"], "sn": sns[14:]}]
                data = draft({"pairs": pairs})
                original = copy.deepcopy(data)
                back, word = roundtrip(data)
                self.assertEqual(list(dict.fromkeys(back["sn"])), sns)
                self.assertEqual(back["pairs"], pairs)
                if n >= 30:
                    self.assertEqual(word, ["LOT: LT900", "REF: RX101", "LOT: LT901", "REF: RX102", f"SN: {docgen.PHU_LUC_NOTE}"])
                    self.assertEqual(cert_writer.preview_html(data).count(docgen.PHU_LUC_NOTE), 1)
                    self.assertEqual(cert_writer.layout(data)["appendix"][0]["sns"], sns)
                else:
                    self.assertFalse(cert_writer.layout(data)["appendix"])
                    self.assertIn(sns[0], " ".join(word))
                self.assertEqual(data, original)
