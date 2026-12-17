"""Offline checks for the review command. Never connect to a live GSKT instance."""
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps/api"))
from app.astra_review import demo, review, snapshot


def photo(n, timestamp):
    return dict(id=str(n), group_id="g", pool_group=None, filename=f"IMG_{n}.jpg",
                taken_src="exif" if timestamp else "file", taken_at=timestamp, status="done",
                ai=json.dumps(dict(photo="tem", ref="XYZ123", sn="PRIVATE-SN")))


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.group = dict(id="g", units=1, item=dict(model="XYZ-123"))
        self.data = dict(groups=[self.group])

    def test_ref_and_ambiguity(self):
        self.assertEqual(demo()["step3"]["candidates"][0]["matches"], ["G1.A1"])
        self.group["item"]["phu_kien"] = [dict(key="a1", ref="XYZ123", co_tem=True)]
        result = review(self.data, [photo(100, 1)])["step3"]["candidates"][0]
        self.assertEqual(result["match_count"], 2)
        self.assertFalse(result["eligible"])

    def test_order_and_user_decisions(self):
        self.data.update(chips={"c": dict(src="ai", userMoved=True, images=["100"])},
                         userSkip={"101": True})
        images = [photo(100, 3), photo(101, 2), photo(102, 1)]
        result = review(self.data, images)
        self.assertEqual(result["step3"]["candidate_count"], 1)
        self.assertEqual(result["step3"]["candidates"][0]["photo"], 1)
        images[0]["taken_src"] = "file"
        result = review(self.data, images)
        self.assertEqual(result["step2"]["order"], "filename")
        self.assertEqual(result["step3"]["candidates"][0]["photo"], 3)
        images[0]["filename"] = "custom.jpg"
        self.assertEqual(review(self.data, images)["step2"]["order"], "upload")

    def test_draft_appendix_and_override(self):
        self.group["source"] = {"kind": "draft"}
        serials = self.group["item"]["sn_doc"] = [str(i) for i in range(29)] + ["0"]
        self.assertEqual(review(self.data, [])["step4"]["appendix_count"], 0)
        serials.append("29")
        self.assertEqual(review(self.data, [])["step4"]["appendix"], ["G1.M"])
        self.group["cells"] = {"main": [["c"]]}
        self.data["chips"] = {"c": {"sn": "X"}}
        self.assertEqual(review(self.data, [])["step4"]["appendix_count"], 0)
        self.group["overrides"] = {"main": {"phu_luc": True}}
        self.assertEqual(review(self.data, [])["step4"]["appendix_count"], 1)

    def test_single_certificate_and_redaction(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "fixture.db"
            with closing(sqlite3.connect(path)) as db:
                db.execute("CREATE TABLE certificates(id,data)")
                db.execute("INSERT INTO certificates VALUES(?,?)", ("a", json.dumps(self.data)))
                db.execute("CREATE TABLE images(cert_id,purged,created_at,id,group_id,pool_group,"
                           "filename,taken_src,taken_at,status,ai,pool_path,pool_seq)")
                for cid, purged in [("a", 0), ("b", 0), ("a", 1)]:
                    db.execute("INSERT INTO images VALUES(?,?,1,?,?,?,?,?,?,?,?,NULL,NULL)",
                               (cid, purged, *photo(100, 1).values()))
                db.commit()
            result = snapshot(path, "a")
            self.assertEqual(result["step2"]["photos"], 1)
            self.assertTrue(result["step3"]["candidates"][0]["eligible"])
            for private in ("PRIVATE-SN", "XYZ", "IMG_"):
                self.assertNotIn(private, json.dumps(result))
            with self.assertRaises(SystemExit):
                snapshot(path, "b")


if __name__ == "__main__":
    unittest.main()
