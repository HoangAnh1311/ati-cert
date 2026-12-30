"""Synthetic transcript and decoded-string checks. No images, OCR engine or model."""
import asyncio
import os
import sys
import unittest
from copy import deepcopy
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from app import barcode, verify, vision


def answer(text, **fields):
    return {"kind": "main", "photo": "tem", "model": "MX42", "confidence": 0.98,
            "text": text, "sn_marker": "SN", "ref": "", "lot": "", "sn": "", "sn_list": [], **fields}


def ground(text, **fields):
    return asyncio.run(verify.ground(answer(text, **fields)))


def codes(result):
    return result["ref"], result["lot"], result["sn"]


class EvidenceTests(unittest.TestCase):
    def test_only_a_close_legible_label_supplies_fields(self):
        raw = answer("Model: MX42\nSN S1094\nLOT L90", sn="S1094", lot="L90", year="2025")
        for framing, box in (("overview", [0, 0, 900, 900]), ("unclear", [100, 300, 910, 890]),
                             ("close", [421, 220, 490, 315]), ("close", [])):
            found = vision.normalize_result(dict(raw, framing=framing, label_box=box), ["main"])
            self.assertEqual(found["photo"], "thiet_bi")
            self.assertFalse(any(found[k] for k in ("sn", "lot", "model", "year", "text")))
        close = vision.normalize_result(dict(raw, framing="close", label_box=[160, 320, 730, 710]), ["main"])
        self.assertEqual(close["sn"], "S1094")

    def test_independent_reader_must_see_the_serial_and_its_own_marker(self):
        ai = answer("REF MX42\nLOT L90\nS/N: 9171", ref="MX42", lot="L90", sn="9171")
        valid = ("Serial No.: 9171", "S/N: 9171", "SN 9171", "(01)123456(21)9171", "LOT L90 SN 9171")
        for line in (*valid, "LOT 9171", "No. 9171", "N° 9171", "№ 9171", "See SN 9171", "SN 9172"):
            with self.subTest(line=line):
                lines = ["REF MX42", "LOT L90", "See SN on label", line]
                with patch.object(verify, "_ocr", return_value=(lines, [], None, [1.0] * len(lines))):
                    out = verify._pixel_check(ai, b"")
                expected = "9171" if line in valid else ""
                self.assertEqual(codes(out), ("MX42", "L90", expected))
        with patch.object(verify, "_ocr", return_value=([], [], None, [])):
            self.assertEqual(verify._pixel_check(ai, b"")["photo"], "thiet_bi")
            self.assertEqual(verify._pixel_check(dict(ai, barcode={"sn": ["9171"]}), b"")["sn"], "9171")

    def test_separate_marker_box_must_be_a_heading_not_an_instruction(self):
        ai = answer("REF MX42\nSN 9171", ref="MX42", sn="9171")
        boxes = [[[x, 0], [x+40, 0], [x+40, 20], [x, 20]] for x in (0, 44)]
        for label in ("SN", "Xem SN trên nhãn", "See SN on label", "LOT"):
            with patch.object(verify, "_ocr", return_value=([label, "9171", "REF MX42"], boxes, None, [1]*3)):
                self.assertEqual(verify._pixel_check(ai, b"")["sn"], "9171" if label == "SN" else "")

    def test_pixel_check_keeps_serial_lists_and_vetoes_swapped_fields(self):
        ai = answer("REF L90\nLOT MX42\nSN X20144 X20145", ref="L90", lot="MX42",
                    sn="X20144", sn_list=["X20144", "X20145"])
        with patch.object(verify, "_ocr", return_value=(["REF MX42", "LOT L90", "SN X20144", "X20145"],
                                                        [], None, [1]*4)):
            out = verify._pixel_check(ai, b"")
        self.assertEqual(codes(out), ("", "", "X20144"))
        self.assertEqual(out["sn_list"], ai["sn_list"])

    def test_legacy_overviews_do_not_contribute_invented_fields(self):
        for fields in (
            dict(text="REF: 8097514\nSN: 8097514\nLOT: 230301", ref="8097514", lot="230301"),
            dict(text="S/N: 30000009\nLOT: L19", sn="30000009", lot="L19"),
            dict(text="Serial No.: 9712\nREF: 123456\nLOT: 202301", ref="123456", sn="9712", lot="202301"),
        ):
            source = answer(**fields)
            out = verify.stored_photo(source)
            self.assertEqual(out["photo"], "thiet_bi")
            self.assertEqual(codes(out), ("", "", ""))
            self.assertEqual(source["photo"], "tem")

    def test_unmarked_board_and_quantity(self):
        fields = dict(ref="8713350946BOARD-X", lot="12", sn="871335094BOARD-X", sn_marker="S/N")
        for kind in ("main", "none"):
            r = ground("MX42\n8713350946BOARD-X\nQTY: 12", kind=kind, **fields)
            self.assertEqual(codes(r), ("", "", ""))
            self.assertEqual((r["photo"], r["sn_list"], r["sn_marker"]), ("khong_sn", [], ""))
            self.assertFalse(r.get("dropped_sn"))
        r = ground("REF 8713350946BOARD-X\nQTY: 12", **fields)
        self.assertEqual(codes(r), (fields["ref"], "", ""))

    def test_no_serial_still_validates_other_fields(self):
        for kind in ("main", "none"):
            r = ground("MX42\nModel No. R98453\nEXP 2026/12", kind=kind, ref="R98453", lot="12")
            self.assertEqual(codes(r), ("", "", ""))
        self.assertEqual(codes(ground("REF R98453 LOT 12", ref="R98453", lot="12")), ("R98453", "12", ""))

    def test_wrong_heading_or_marker_claim_is_not_evidence(self):
        for text in ("", "MX42", "Model No. TM17845302", "Board No. TM17845302", "LOT N° TM17845302",
                     "REF: TM17845302", "SN XT00345 TM17845302", "SN XT00345\nTM17845302",
                     "SN XT00345\n3 TM17845302", "SNORE TM17845302", "PART-SN-TM17845302"):
            with self.subTest(text=text):
                r = ground(text, sn="TM17845302", sn_marker="S/N")
                self.assertFalse(r["sn"])
        r = ground("LOT B32781 SN F84750 REF L72340", ref="B32781", lot="F84750", sn="L72340")
        self.assertEqual(codes(r), ("", "", ""))

    def test_whole_codes_and_independent_similar_serial(self):
        text = "REF R6011457 LOT AB9265 S/N R6011458"
        self.assertEqual(codes(ground(text, ref="R6011457", lot="AB9265", sn="R6011458")),
                         ("R6011457", "AB9265", "R6011458"))
        self.assertEqual(codes(ground(text, ref="R601145", lot="9265", sn="R6011457")), ("", "", ""))

    def test_heading_variants(self):
        for text in ("P/N: BX-23 Batch No. T5831 S/N: M9A310", "Cat. No. BX-23 | LOT T5831 | Serial Number M9A310",
                     "[REF] BX-23\n[LOT] T5831\n[SN] M9A310", "Part No.\nBX-23\nLOT\nT5831\nSeriennummer: M9A310",
                     "REF LOT Serial No.\nBX-23 T5831 M9A310"):
            with self.subTest(text=text):
                self.assertEqual(codes(ground(text, ref="BX-23", lot="T5831", sn="M9A310", sn_marker="")),
                                 ("BX-23", "T5831", "M9A310"))
        self.assertEqual(ground("SN\nSE 0407", sn="SE0407")["sn"], "SE0407")

    def test_dates_are_not_serials(self):
        for date in ("2026", "2025-10", "11/2024", "2026-09-30", "31.10.2024", "20250718"):
            with self.subTest(date=date):
                self.assertFalse(ground("SN " + date, sn=date)["sn"])
                self.assertFalse(ground("MFG " + date, sn=verify._norm(date))["sn"])
        self.assertEqual(ground("MX42\nS/N: 202506009X", sn="202506009X")["sn"], "202506009X")

    def test_gs1_roles(self):
        for ai in ("240", "241"):
            text = f"(01)00888912345678(11)240515(17)280601({ai})BX-23(10)T5831(21)M9A310"
            self.assertEqual(codes(ground(text, ref="BX-23", lot="T5831", sn="M9A310")), ("BX-23", "T5831", "M9A310"))
            self.assertEqual(codes(ground(text, ref="00888912345678", lot="280601", sn="240515")), ("", "", "M9A310"))
        r = ground("MX42\n(10)XB01478(17)290715", ref="XB01478", sn="XB01478", lot="XB01478")
        self.assertEqual(codes(r), ("", "XB01478", ""))
        r = ground("MX42\n(10)SN-XB01478(17)290715", sn="XB01478", lot="SN-XB01478")
        self.assertEqual(codes(r), ("", "SN-XB01478", ""))

    def test_serial_repeated_as_gs1_lot(self):
        raw = answer("MX42\nSN AB97145\n(10)AB97145", sn="AB97145")
        normalized = vision.normalize_result(raw, ["main", "other", "none"])
        r = asyncio.run(verify.ground(normalized))
        self.assertEqual(r["sn"], "AB97145")

    def test_lists_require_a_printed_run_or_column(self):
        good = ["BX12071", "BX12072", "BX12073"]
        for text in ("SN: BX12071, BX12072; BX12073", "SN\nBX12071\nBX12072\nBX12073",
                     "Unit S/N\n1 BX12071\n2 BX12072\n3 BX12073", "(21)BX12071(21)BX12072(21)BX12073"):
            with self.subTest(text=text):
                r = ground(text + "\nLOT BX12074\n2025-03-01", sn=good[0],
                           sn_list=good + ["BX12074", "2025-03-01", "BX12075"])
                self.assertEqual((r["sn"], r["sn_list"]), (good[0], good))
        r = ground("MX42\nSN: " + " ".join(good), sn="".join(good))
        self.assertEqual(r["sn_list"], good)
        r = ground("(10)BX12071(21)BX12072", sn=good[0], sn_list=good)
        self.assertEqual((r["sn"], r["sn_list"]), (good[1], []))

    def test_stored_validation_uses_typed_fields_only_and_is_repeatable(self):
        stored = answer("Model: MX42", sn="TM17845302", sn_marker="S/N", ref="R0114", lot="B82601",
                        barcode={"ref": ["R0114"], "lot": ["B82601"], "raw": ["TM17845302"]}, check="prior")
        original = deepcopy(stored)
        checked = verify.validate_codes(stored)
        self.assertEqual(codes(checked), ("R0114", "B82601", ""))
        self.assertEqual(stored, original)
        self.assertEqual(verify.validate_codes(checked), checked)
        self.assertTrue(checked["check"].startswith("prior"))
        stored["barcode"]["sn"] = ["TM17845302"]
        self.assertEqual(verify.validate_codes(stored)["sn"], "TM17845302")
        self.assertFalse(verify.validate_codes(answer("Model: MX42", sn="TM17845302", sn_marker="S/N"))["sn"])

    def test_barcode_does_not_promote_rejected_lot(self):
        r = ground("MX42\nLOT XY78963", sn="XY78963", lot="XY78963")
        r = barcode.reconcile(r, barcode.fields([{"text": "(10)XY78963"}]))
        self.assertEqual((r["photo"], r["sn"], r["lot"]), ("khong_sn", "", "XY78963"))
        self.assertFalse(r.get("dropped_sn"))


if __name__ == "__main__":
    unittest.main()
