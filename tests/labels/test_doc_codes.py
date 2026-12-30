"""Synthetic saved certificates only; the DOCX test uses an in-memory template."""
import copy
import sys
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from docx import Document

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "api"))
from app import docgen  # noqa: E402


def certificate(*chips):
    placed = {str(i): dict(c) for i, c in enumerate(chips)}
    group = {"id": "g", "units": len(chips), "item": {"ten_hang": "Máy thử", "model": "BD052R"},
             "cells": {"main": [[key] for key in placed]}, "overrides": {}}
    return {"groups": [group], "chips": placed}


def codes(cert, row=0):
    values = docgen.build_preview(cert)["rows"][row]["values"]
    return tuple(values.get(f, "") for f in ("ref", "lot", "sn"))


def exported_text(cert):
    fixture = Document()
    for rows, cols in [(1, 2), (3, 3), (1, 2), (1, 2)]:
        fixture.add_table(rows, cols)
    with patch.object(docgen, "Document", return_value=fixture):
        output = Document(BytesIO(docgen.build_docx(cert)))
    return "\n".join(cell.text for table in output.tables for cell in table._cells)


class DocumentCodes(unittest.TestCase):
    legacy = {"src": "ai", "images": ["i"], "model": "BD052R", "ref": "2000015817PCBA-HN",
              "lot": "12", "sn": "200001581PCBA-HN"}

    def test_saved_ai_read_not_printed_or_mutated(self):
        cert = certificate({**self.legacy, "ai0": dict(self.legacy), "userMoved": True})
        before = copy.deepcopy(cert)
        self.assertEqual(codes(cert), ("", "", ""))
        preview = docgen.build_preview(cert)
        self.assertTrue(any("REF, LOT, SN" in w for w in preview["warnings"]))
        self.assertTrue(any("REF, LOT, SN" in i["text"] for i in preview["rows"][0]["issues"]))
        printed = exported_text(cert)
        self.assertIn("BD052R", printed)
        for token in ("REF:", "LOT:", "SN:", "200001581"):
            self.assertNotIn(token, printed)
        self.assertEqual(cert, before)

    def test_value_bound_evidence_and_unrelated_legacy_serial(self):
        chip = {"src": "ai", "ref": "R-101", "lot": "B2025", "sn": "S1020"}
        self.assertEqual(codes(certificate(chip)), ("", "", "S1020"))
        chip["codeProof"] = {"ref": "r101", "lot": "B2024"}
        self.assertEqual(codes(certificate(chip)), ("R-101", "", "S1020"))
        chip["codeProof"] = {"ref": True, "lot": "B2025"}
        self.assertEqual(codes(certificate(chip)), ("", "B2025", "S1020"))
        proved = {**self.legacy, "codeProof": {"sn": self.legacy["sn"]}}
        self.assertEqual(codes(certificate(proved)), ("", "", self.legacy["sn"]))
        cleared = {**self.legacy, "ai0": dict(self.legacy), "ref": "", "lot": ""}
        self.assertEqual(codes(certificate(cleared)), ("", "", ""))
        for rejected in ("", "DIFFERENT"):
            chip["codeProof"] = {"sn": rejected}
            self.assertEqual(codes(certificate(chip)), ("", "", ""))

    def test_normalized_cross_field_conflicts(self):
        for field in ("ref", "lot", "model", "ky_ma_hieu"):
            with self.subTest(field=field):
                cert = certificate({"src": "ai", field: "A-512", "sn": "a 512"})
                self.assertEqual(codes(cert), ("", "", ""))
        cert = certificate({"src": "ai", "sn": "R101", "ref": "R-101", "codeProof": {"ref": "R101"}})
        self.assertEqual(codes(cert), ("R-101", "", ""))
        cert = certificate({"src": "ai", "sn": "s001", "ref": "bd-052r", "codeProof": {"ref": "BD052R"}})
        self.assertEqual(codes(cert), ("", "", "s001"))
        cert = certificate({"src": "ai", "sn": "s001", "ref": "r-10", "codeProof": {"ref": "R10"}},
                           {"src": "manual", "sn": "R10"})
        self.assertEqual(codes(cert), ("", "", "s001; R10"))

    def test_only_reviewed_fields_are_exempt(self):
        for reviewed in ({"src": "manual"}, {"userConfirmed": True}):
            self.assertEqual(codes(certificate({**self.legacy, **reviewed})),
                             (self.legacy["ref"], "12", self.legacy["sn"]))
        edited = {**self.legacy, "ai0": dict(self.legacy), "lot": "B9988"}
        self.assertEqual(codes(certificate(edited)), ("", "B9988", ""))
        edited["sn"] = "REVIEWED"
        self.assertEqual(codes(certificate(edited)), ("", "B9988", "REVIEWED"))

    def test_facts_cannot_restore_rejected_codes_or_add_serials(self):
        cert = certificate(self.legacy)
        group = cert["groups"][0]
        group["item"]["phu_kien"] = [{"key": "a", "ten": "Đầu dò", "co_tem": True, "sl_moi_may": 1}]
        group["facts"] = {"main": [{"image": "a", "ref": "R999", "lot": "L999", "year": "2024"}],
                          "a": [{"image": "b", "sn": "BAD", "ref": "R001", "lot": "L001", "codeProof": {"lot": "L001"}}]}
        self.assertEqual(codes(cert), ("", "", ""))
        self.assertEqual(codes(cert, 1), ("", "L001", ""))
        self.assertEqual(docgen.build_preview(cert)["rows"][0]["values"]["year"], "2024")

    def test_lot_pairs_obey_proof_and_overrides(self):
        cert = certificate(*[{"src": "ai", "lot": lot, "sn": sn, "codeProof": {"lot": lot}}
                             for lot, sn in [("B101", "S111"), ("B102", "S222")]])
        self.assertIn("LOT: B101\nSN: S111\nLOT: B102\nSN: S222", exported_text(cert))
        cert["chips"]["2"] = {"src": "ai", "sn": "S333", "lot": "BAD"}
        group = cert["groups"][0]
        group["units"] = 3
        group["cells"]["main"].append(["2"])
        self.assertIn("SN: S333\nLOT: B101\nSN: S111\nLOT: B102\nSN: S222", exported_text(cert))
        self.assertTrue(any("LOT của SN: S333" in w for w in docgen.build_preview(cert)["warnings"]))
        self.assertNotIn("BAD", exported_text(cert))
        group["units"] = 2
        group["item"]["lot"] = "DOC"
        self.assertIn("LOT: DOC\nSN: S111; S222", exported_text(cert))
        group["overrides"]["main"] = {"lot": "MANUAL"}
        self.assertIn("LOT: MANUAL\nSN: S111; S222", exported_text(cert))

    def test_serial_free_accessory_and_shared_fields(self):
        cert = certificate({"sn": "M001"})
        group = cert["groups"][0]
        group["item"]["phu_kien"] = [dict(key="a", ten="Cap", co_tem=True, sl_moi_may=15)]
        group["cells"]["a"] = [["x", "y"]]
        cert["chips"].update(x=dict(ref="R1", lot="L1", year="2025"), y=dict(ref="R2", lot="L1"))
        row = docgen.build_preview(cert)["rows"][1]
        self.assertEqual(row["issues"], [])
        self.assertEqual([v for v, _ in row["lines"]], ["Cap", "LOT: L1", "REF: R1; R2", "Năm sản xuất: 2025"])
        cert["chips"]["y"].update(ref="R1", lot="L2")
        self.assertIn("REF: R1\nLOT: L1; L2", exported_text(cert))
        group["item"]["phu_kien"][0]["sn_doc"] = ["EXP01"]
        self.assertTrue(any("SN" in i["text"] for i in docgen.build_preview(cert)["rows"][1]["issues"]))

    def test_distinct_branches_and_repeat_photos(self):
        cert = certificate(*[dict(ref=r, lot=l, sn=s) for l, r, s in [
            ("L1", "R1", "S1"), ("L1", "R2", "S2"), ("L2", "R1", "S3"),
            ("L2", "R1", "S3"), ("L2", "R1", "S1")]])
        group = cert["groups"][0]
        group["units"] = 3
        group["cells"]["main"] = [["0", "4"], ["1"], ["2", "3"]]
        result = docgen.build_preview(cert)
        self.assertEqual(result["rows"][0]["checks"][-1]["value"], "3/3")
        self.assertFalse(result["general"])
        self.assertIn("LOT: L1\nREF: R1\nSN: S1\nLOT: L2\nREF: R1\nSN: S1; S3\nLOT: L1\nREF: R2\nSN: S2", exported_text(cert))

    def test_single_model_many_lots(self):
        cert = certificate(dict(model="MX", lot="L1", sn="S1"), dict(model="MX", lot="L2", sn="S2"))
        printed = exported_text(cert)
        self.assertIn("MX\nLOT: L1\nSN: S1\nLOT: L2\nSN: S2", printed)
        self.assertNotIn("REF: MX", printed)

    def test_lot_links_survive_appendix_without_moving_serial_slots(self):
        cert = certificate(*[dict(ref="R1", lot=f"L{i%2}", sn=f"S{i:03d}") for i in range(30)])
        entry = docgen.build_preview(cert)["appendix"][0]
        self.assertEqual(len(entry["sns"]), 30)
        self.assertIn("LOT: L0 · STT: 1, 3, 5", entry["lot_lines"][0])
        self.assertIn("LOT: L1 · STT: 2, 4, 6", entry["lot_lines"][1])

    def test_same_serial_only_once_in_counts_and_appendix(self):
        cert = certificate({"src": "ai", "sn": "S-001"}, {"src": "ai", "sn": "s001"}, self.legacy)
        group = cert["groups"][0]
        group["overrides"]["main"] = {"phu_luc": True}
        preview = docgen.build_preview(cert)
        self.assertEqual(preview["appendix"][0]["sns"], ["S-001", "", ""])
        self.assertEqual(preview["rows"][0]["checks"][-1]["value"], "1/3")
        self.assertNotIn("200001581", exported_text(cert))
        group["item"]["phu_kien"] = [{"ten": "Đầu dò", "co_tem": True, "sl_moi_may": 1}]
        cert["chips"]["other"] = {"src": "manual", "sn": "S 001"}
        group["cells"]["a1"] = [["other"]]
        self.assertEqual(docgen.build_preview(cert)["appendix"][0]["sns"], ["", "", ""])
        self.assertEqual(codes(cert, 1)[2], "S 001")

    def test_draft_fallback_and_accessory(self):
        cert = certificate(self.legacy)
        group = cert["groups"][0]
        group["source"] = {"kind": "draft"}
        group["item"].update(ref="R-DOC", lot="L-DOC", sn_doc=["D-101"], phu_kien=[
            {"key": "a", "ten": "Đầu dò", "co_tem": True, "sl_moi_may": 1, "sn_doc": ["D-102"]}])
        group["cells"]["a"] = [["0"]]
        self.assertEqual(codes(cert), ("R-DOC", "L-DOC", "D-101"))
        self.assertEqual(codes(cert, 1), ("", "", "D-102"))
        group["overrides"]["a"] = {"ref": "A-MANUAL", "phu_luc": True}
        appendix = docgen.build_preview(cert)["appendix"][0]
        self.assertEqual((appendix["code"], appendix["sns"]), ("REF: A-MANUAL", ["D-102"]))

    def test_appendix_threshold_uses_printable_serials(self):
        serials = [f"S{i:04}" for i in range(30)]
        cert = certificate(*[{"src": "ai", "sn": sn} for sn in serials])
        self.assertEqual(docgen.build_preview(cert)["appendix"][0]["sns"], serials)
        cert["chips"]["29"]["sn"] = "s-0000"
        self.assertFalse(docgen.build_preview(cert)["appendix"])
        self.assertEqual(codes(cert)[2], "; ".join(serials[:-1]))


if __name__ == "__main__":
    unittest.main()
