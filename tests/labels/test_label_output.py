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
