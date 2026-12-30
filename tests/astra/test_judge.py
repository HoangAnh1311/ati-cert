"""Offline independent-review tests. No live photos or model calls."""
import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

from app import astra_judge as judge


def photo(key, **fields):
    ai = dict(photo="khong_sn", kind="main", ref="RX401", lot="B103", text="REF RX401\nLOT B103")
    ai.update(fields)
    return dict(id=key, group_id="g", filename=f"IMG_{key}.jpg", status="done", created_at=int(key),
                taken_src="exif", taken_at=int(key), ai=json.dumps(ai), key_thumb="test_thumb.jpg")


class JudgeTests(unittest.TestCase):
    def setUp(self):
        self.acc = dict(key="a", co_tem=True, sl_moi_may=1, ten="PRIVATE", ref="RX401")
        self.group = dict(id="g", units=2, item=dict(model="MX100", phu_kien=[self.acc]),
                          cells={"main": [["c"]], "a": [["left"], ["right"]]})
        self.chip = dict(src="ai", images=["2"])
        self.data = dict(groups=[self.group], chips={"c": self.chip, "left": dict(images=["1"]),
                                                    "right": dict(images=["3"])})
        self.images = [photo("3"), photo("2"), photo("1")]

    def test_independent_of_first_assignment_and_capture_order(self):
        case, = judge.cases(self.data, self.images)
        self.assertEqual(case[:8], [2, 1, 1, 2, 2, 0, 1, 1])
        self.assertEqual(judge.finding(case, 2)["reason"], "ref")
        self.assertFalse(judge.finding(case, 0)["suggest"])
        self.assertIsNone(judge.finding(case, 4))
        for text in ["RX401", "B103", "PRIVATE", "IMG_"]:
            self.assertNotIn(text, json.dumps(case))
        self.images[0]["taken_src"] = "file"
        self.assertEqual(judge.cases(self.data, self.images)[0][3:5], [0, 0])

    def test_user_choices_and_paper_are_not_reviewed(self):
        for field in ("userConfirmed", "userMoved"):
            self.chip[field] = True
            self.assertFalse(judge.cases(self.data, self.images))
            del self.chip[field]
        self.assertFalse(judge.cases(dict(self.data, userSkip={"2": True}), self.images))
        self.assertFalse(judge.cases(self.data, [photo("2", photo="giay_to")]))
        self.group["overrides"] = {"main": {"keep_doc": True}}
        self.assertFalse(judge.cases(self.data, self.images))

    def test_no_suggestion_from_ambiguous_codes_or_conflicts(self):
        self.group["item"]["model"] = "RX401"
        case, = judge.cases(self.data, self.images)
        self.assertFalse(judge.finding(case, 2)["suggest"])
        self.group["item"]["model"] = "MX100"
        for index, flag, reason in [(10, 2, "disagree"), (9, 1, "unsupported"), (8, 1, "duplicate")]:
            case, = judge.cases(self.data, self.images)
            case[index] = flag
            self.assertEqual(judge.finding(case, 2)["reason"], reason)
            self.assertFalse(judge.finding(case, 2)["suggest"])
        self.assertFalse(judge.cases(self.data, [photo("2", text="LOT B103", ref="", model="RX401")]))

    def test_distinct_serial_capacity_and_documented_match(self):
        self.acc.update(sn_doc=["SN765432"])
        self.data["chips"]["left"]["sn"] = "S1234"
        self.data["chips"]["right"]["sn"] = "S1234"
        case, = judge.cases(self.data, [photo("2", photo="tem", sn="SN765432", ref="", lot="", text="S/N SN765432")])
        self.assertEqual(judge.finding(case, 2)["reason"], "document")
        self.data["chips"]["right"]["sn"] = "S5678"
        case, = judge.cases(self.data, [photo("2", photo="tem", sn="SN765432", ref="", lot="", text="S/N SN765432")])
        self.assertEqual(judge.finding(case, 2)["reason"], "full")

    def test_blind_visual_read_cannot_replace_ocr(self):
        before = json.dumps(self.images)
        for reply, state in [(["", "RX401", "B103", ""], 1), (["", "RX401", "B104", ""], 2), (None, 0)]:
            case, = judge.cases(self.data, self.images)
            with patch.object(judge, "_blind_read", AsyncMock(return_value=reply)):
                asyncio.run(judge.compare_images([case], self.images, self.data))
            self.assertEqual(case[10], state)
            self.assertEqual(judge.finding(case, 2)["suggest"], state != 2)
        self.assertEqual(json.dumps(self.images), before)

    def test_second_pass_is_bounded_and_optional(self):
        case, = judge.cases(self.data, self.images)
        with patch.object(judge, "_blind_read", AsyncMock(side_effect=OSError)) as read:
            asyncio.run(judge.compare_images([case] * 10, self.images, self.data))
        self.assertEqual(read.await_count, 3)
        self.assertEqual(case[10], 0)

    def test_blind_reader_requests_only_the_image_and_checks_each_marker(self):
        raw = json.dumps(dict(text="REF RX401\nLOT B103", ref="RX401", lot="B103", sn="B103"))
        with patch("app.storage.storage.read", return_value=b"fixture"), \
                patch.object(judge.vision, "_complete", AsyncMock(return_value=raw)) as complete:
            result = asyncio.run(judge._blind_read(None, "test_thumb.jpg"))
        self.assertEqual(result, ["", "RX401", "B103", ""])
        payload = complete.await_args.args[1]
        self.assertNotIn("RX401", json.dumps(payload))
        self.assertNotIn("B103", json.dumps(payload))
