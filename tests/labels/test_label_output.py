"""Saved drafts: proof must come from the correct photo, row and certificate."""
import unittest
from unittest.mock import patch

from app import db, docgen, label_evidence


def photo(key, text, **fields):
    return {"group_id": "g", "status": "done", "id": key, "ai": {"text": text, "photo": "tem", **fields}}


class OutputProof(unittest.TestCase):
    def setUp(self):
        self.chip = {"src": "ai", "sn": "S123456", "lot": "12", "images": ["first", "second"],
                     "ai0": {"sn": "S123456", "lot": ""}, "codeProof": {"sn": "S123456", "lot": "12"}}
        self.item = {"ten_hang": "Thiết bị", "model": "MX100", "phu_kien": [
            {"key": "a1", "ten": "Đầu dò", "co_tem": True, "model": "PX200", "sl_moi_may": 1}]}
        self.group = {"id": "g", "units": 1, "item": self.item, "cells": {"main": [["c"]]},
                      "facts": {"main": [{"image": "third", "ref": "R3456", "lot": "L6789"}]}}
        self.photos = [
            photo("first", "Model: PX200\nSN S123456\nLOT 12", sn="S123456", lot="12"),
            photo("second", "Model: MX100", sn="S123456", sn_marker="S/N"),
            photo("third", "Model: MX100\nLOT L6789", ref="R3456", lot="L6789", photo="khong_sn"),
        ]

    def result(self):
        data = {"groups": [self.group], "chips": {"c": self.chip}}
        with patch.object(db, "query", return_value=self.photos), patch.object(db, "image_to_dict", side_effect=lambda r: r):
            label_evidence.check_output("test", data)
        values = docgen.build_preview(data)["rows"][0]["values"]
        return tuple(values.get(k, "") for k in ("sn", "ref", "lot"))

    def test_mixed_photos_and_empty_original_lot(self):
        self.assertEqual(self.result(), ("", "", "L6789"))

    def test_legacy_merged_photos_recover_both_verified_branches(self):
        self.group["facts"] = {}
        self.photos = [photo(k, f"Model: MX100\nSN S123456\nREF {r}\nLOT {l}", sn="S123456", ref=r, lot=l)
                       for k, r, l in [("first", "R100", "L100"), ("second", "R200", "L200")]]
        self.chip.update(ref="R100", lot="L100")
        self.assertEqual(self.result(), ("S123456", "R100; R200", "L100; L200"))
        preview = docgen.build_preview({"groups": [self.group], "chips": {"c": self.chip}})
        self.assertEqual(preview["rows"][0]["code_lines"],
                         [("LOT", "L100"), ("REF", "R100"), ("SN", "S123456"),
                          ("LOT", "L200"), ("REF", "R200"), ("SN", "S123456")])

    def test_verified_short_lot_and_ref_prefixes_remain_distinct(self):
        from app.sequence import row_facts
        images = [photo(k, f"REF {r}\nLOT {l}", ref=r, lot=l, photo="khong_sn")
                  for k, r, l in [("first", "RX100", "12"), ("second", "RX1002", "1234")]]
        checked = list(label_evidence.for_placement(images, label_evidence.inspect_photos(self.item, images)))
        facts = row_facts(checked, {im["id"]: {"kind": "main"} for im in images})
        self.assertEqual([(f["ref"], f["lot"]) for f in facts["main"]], [("RX100", "12"), ("RX1002", "1234")])

    def test_confirmed_user_input_survives(self):
        self.chip.update(userConfirmed=True)
        self.assertEqual(self.result(), ("S123456", "", "12"))

    def test_valid_serial_but_foreign_lot(self):
        self.photos[1]["ai"]["text"] += "\nS/N S123456"
        self.assertEqual(self.result(), ("S123456", "", "L6789"))

    def test_no_guess_from_note_and_no_cross_group_proof(self):
        self.photos[0]["group_id"] = "other"
        self.photos[1]["ai"]["check"] = "Bỏ SN S123456: không có ký hiệu"
        proof = label_evidence.inspect_photos(self.item, self.photos)
        placed = list(label_evidence.for_placement(self.photos, proof))
        self.assertEqual(placed[1]["ai"]["sn"], "")
        self.assertEqual(placed[1]["ai"]["check"], "")
        self.assertEqual(self.photos[1]["ai"]["sn"], "S123456")
        self.assertEqual(self.result(), ("", "", "L6789"))


if __name__ == "__main__":
    unittest.main()
