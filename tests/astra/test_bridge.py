"""Offline bridge tests: real SQLite schema, synthetic config/evidence, in-process HTTPS."""
import io
import json
import secrets
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
CID = "0123456789ab"


class BridgeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # db.py opens its database on import. Never load the application's config or .env.
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        package = types.ModuleType("_bridge_test")
        package.__path__ = [str(ROOT / "apps/api/app"), str(ROOT / "app")]
        package.config = types.SimpleNamespace(DATA_DIR=Path(tmp.name))
        modules = patch.dict(sys.modules, {"_bridge_test": package})
        modules.start()
        cls.addClassCleanup(modules.stop)
        from _bridge_test import astra, db

        cls.addClassCleanup(db._conn.close)
        cls.bridge, cls.db = astra, db
        cls.api = FastAPI()
        cls.api.include_router(astra.router)

    def setUp(self):
        self.client = TestClient(self.api, base_url="https://testserver")
        self.addCleanup(self.client.close)
        for table in ("certificates", "deleted_images", "kv", "review_devices"):
            self.db.execute("DELETE FROM " + table)
        self.clock = Mock(return_value=self.db.db_now())
        clock = patch.object(self.db, "now", self.clock)
        clock.start()
        self.addCleanup(clock.stop)
        self.evidence = {"step3": {"candidates": [
            {"photo": 1, "eligible": True, "has_sn": True},
            {"photo": 2, "eligible": False, "has_sn": True},
            {"photo": 3, "eligible": True, "has_sn": False},
            {"photo": 4, "eligible": True, "has_sn": True},
        ]}}
        self.snapshot = Mock(return_value=self.evidence)
        review = patch("_bridge_test.astra_review.snapshot", self.snapshot)
        review.start()
        self.addCleanup(review.stop)
        old = self.clock() - 60
        self.db.execute("INSERT INTO certificates(id,data,created_at,updated_at) VALUES(?,?,?,?)",
                        (CID, '{"groups":[{"id":"private"}]}', old, old))
        for image in ("a", "b"):
            self.db.execute("""INSERT INTO images(id,cert_id,group_id,unit,sha256,status,created_at,updated_at)
                            VALUES(?,?, 'private',1,?,'done',?,?)""", (image, CID, image, old, old))

    def cli(self, command, lines=""):
        with patch.object(sys, "argv", ["astra", command]), patch.object(sys, "stdin", io.StringIO(lines)), \
                patch.object(sys, "stdout", io.StringIO()) as out:
            self.bridge.main()
            return out.getvalue().splitlines()

    def pair(self, token=None):
        return self.client.post("/api/astra/pair", json={"token": token or self.bridge.issue_token()})

    def status(self, cid=CID):
        response = self.client.post("/api/astra/status", json={"cert_id": cid})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def tick(self, state="ready", **kwargs):
        return self.bridge._tick({"state": state, **kwargs})

    def terminal(self, key, action="tick", **fields):
        return self.client.post("/api/astra/device", headers={"Authorization": "Bearer " + key},
                                json={"action": action, "state": "ready", **fields})

    def approve(self, key, provider="codex", browser=None, origin="https://testserver"):
        return (browser or self.client).post("/api/astra/connect", headers={"Origin": origin},
                                             json={"provider": provider, "digest": self.bridge._hash(key)})

    def test_local_device_requires_explicit_one_time_approval(self):
        key = secrets.token_urlsafe(32)
        self.assertEqual(self.client.post("/api/astra/device", json={}).status_code, 401)
        self.assertEqual(self.terminal(key).status_code, 401)
        self.assertEqual(self.terminal(key, "begin", provider="codex").json()["state"], "pending")
        self.assertEqual(self.terminal(key, "begin", provider="codex").status_code, 409)
        self.assertEqual(self.terminal(key).status_code, 403)
        self.assertEqual(self.approve(key, "claude").status_code, 403)
        self.assertEqual(self.approve(key, origin="https://other.test").status_code, 403)
        self.assertEqual(self.terminal(key, "poll").json()["state"], "pending")
        self.assertTrue(self.approve(key).json()["ok"])
        self.assertEqual(self.approve(key).status_code, 403)
        self.assertEqual(self.terminal(key, "poll").json()["state"], "connected")
        self.assertEqual(self.status()["state"], "offline")
        self.assertEqual(self.terminal(key).json(), {"job": None})
        self.assertEqual(self.status(None), {"state": "ready", "provider": "codex", "result": None})
        self.assertNotIn(key, str(dict(self.db.query_one("SELECT * FROM review_devices"))))
        self.assertEqual(self.client.post("/api/astra/disconnect", json={},
                                         headers={"Origin": "https://testserver"}).status_code, 200)
        self.assertEqual(self.terminal(key).status_code, 401)
        self.assertEqual(self.status()["state"], "unpaired")
        self.assertFalse(self.db.query("SELECT key FROM kv WHERE key GLOB 'astra:local:*'"))

    def test_device_queues_budgets_and_results_are_independent_even_for_same_draft(self):
        a, b = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        other = TestClient(self.api, base_url="https://testserver")
        self.addCleanup(other.close)
        self.tick()
        for key, name, browser in ((a, "codex", self.client), (b, "claude", other)):
            self.assertTrue(self.terminal(key, "begin", provider=name).is_success)
            self.assertTrue(self.approve(key, name, browser).is_success)
            self.assertIsNone(self.terminal(key).json()["job"])
        self.assertEqual(self.status()["provider"], "codex")
        self.assertIsNone(self.terminal(b).json()["job"])
        first = self.terminal(a).json()["job"]
        self.assertIsNone(self.tick())
        self.assertEqual(self.db.kv_get(self.bridge.WORKER)["starts"], [])
        self.terminal(a, completed={"id": first["id"], "photos": [4]})
        self.assertEqual(self.status()["result"], [4])
        poll = lambda: other.post("/api/astra/status", json={"cert_id": CID}).json()
        self.assertEqual(poll(), {"state": "ready", "result": None, "provider": "claude"})
        second = self.terminal(b).json()["job"]
        self.assertNotEqual(first["id"], second["id"])
        self.terminal(b, completed={"id": first["id"], "photos": [1]})
        self.assertIsNone(poll()["result"])
        self.terminal(b, completed={"id": second["id"], "photos": [1]})
        self.assertEqual(poll()["result"], [1])
        self.assertEqual(self.status()["result"], [4])
        self.terminal(a, "close")
        self.assertEqual(self.status()["state"], "unpaired")
        self.assertEqual(poll()["result"], [1])

    def test_device_replacement_expiry_and_revocation_during_snapshot(self):
        a, b, c = [secrets.token_urlsafe(32) for _ in range(3)]
        self.terminal(a, "begin", provider="codex")
        self.clock.return_value += 300
        self.assertEqual(self.approve(a).status_code, 403)
        for key in (a, b):
            self.terminal(key, "begin", provider="codex")
            self.assertTrue(self.approve(key).is_success)
        self.assertEqual(self.terminal(a).status_code, 401)
        self.terminal(b)
        self.status()

        def revoke(*args):
            self.terminal(b, "close")
            return self.evidence

        self.snapshot.side_effect = revoke
        self.assertEqual(self.terminal(b).status_code, 401)
        self.terminal(c, "begin", provider="codex")
        self.assertTrue(self.approve(c).is_success)
        self.clock.return_value += self.bridge.SESSION
        self.assertEqual(self.terminal(c).status_code, 401)
        self.assertEqual(self.status()["state"], "unpaired")

    def start(self):
        self.assertEqual(self.pair().status_code, 200)
        self.tick()
        self.assertEqual(self.status(), {"state": "ready", "result": None})
        self.snapshot.assert_not_called()
        return self.tick()

    def test_pairing_and_expiry(self):
        self.tick()
        with patch.object(self.bridge, "_revision", side_effect=AssertionError):
            self.assertEqual(self.status(), {"state": "unpaired", "result": None})
        self.assertIsNone(self.tick())
        token, = self.cli("pair")
        self.assertNotIn(token, str(self.db.kv_get("astra:pair")))
        self.clock.return_value += 600
        self.assertEqual(self.pair(token).status_code, 403)
        token, = self.cli("pair")
        self.assertEqual(self.pair("wrong").status_code, 403)
        cookie = self.pair(token).headers["set-cookie"]
        for attr in ("__Host-gskt-astra=", "HttpOnly", "Secure", "SameSite=strict", "Path=/", "Max-Age=2592000"):
            self.assertIn(attr, cookie)
        self.assertNotIn("Domain", cookie)
        self.assertEqual(self.pair(token).status_code, 403)
        self.assertEqual(self.status()["state"], "offline")
        self.clock.return_value += 30 * 86400
        self.assertEqual(self.status()["state"], "unpaired")

    def test_jsonl_and_heartbeat(self):
        self.pair()
        lines = self.cli("worker", 'bad\n{"state":"busy"}\n{"state":"error"}\n{"state":"ready"}\n')
        self.assertEqual([json.loads(line) for line in lines], [{"job": None}] * 4)
        self.assertEqual(self.status(None)["state"], "ready")
        self.assertIsNone(self.tick())
        self.status()
        self.assertIsNone(self.tick("busy"))
        self.assertEqual(self.status(None)["state"], "busy")
        self.assertIsNone(self.tick("error"))
        self.assertEqual(self.status()["state"], "error")
        self.clock.return_value += 35
        self.assertEqual(self.status(), {"state": "offline", "result": None})
        self.assertIsNone(self.tick())
        self.snapshot.assert_not_called()

    def test_empty_selection_does_not_spend_budget(self):
        self.snapshot.return_value = {"step3": {"candidates": []}}
        self.assertIsNone(self.start())
        self.assertEqual(self.status()["result"], [])
        self.assertEqual(self.db.kv_get(self.bridge.WORKER)["starts"], [])

    def test_step_checks_before_photos_and_during_ocr_without_cli(self):
        from app.astra_review import snapshot
        self.snapshot.side_effect = snapshot
        part = dict(ten="PRIVATE", sl_moi_may=1, don_vi="Bộ", co_tem=False)
        data = {"groups": [{"id": "g", "units": 2, "item": {"phu_kien": [part, part]}}]}
        self.db.execute("UPDATE certificates SET data=?", (json.dumps(data),))
        self.db.execute("UPDATE images SET purged=1")
        self.pair()
        self.tick()

        def poll(step):
            return self.client.post("/api/astra/status", json={"cert_id": CID, "step": step}).json()

        self.assertNotIn("check", poll(1))
        self.assertIsNone(self.tick())
        self.assertEqual(poll(1)["check"]["repeated"], [[1, 1, 2]])
        self.assertNotIn("PRIVATE", str(poll(1)))
        self.assertNotIn("check", poll(True))
        self.assertEqual(poll(3)["check"]["tray"], 0)
        self.assertEqual(poll(4)["check"]["differences"], 1)
        self.assertEqual(self.snapshot.call_count, 1)
        self.db.execute("UPDATE images SET purged=0,status='pending'")
        self.assertNotIn("check", poll(2))
        self.assertIsNone(self.tick("busy"))
        self.assertEqual(poll(2)["check"]["in_progress"], 2)
        self.assertEqual(self.db.kv_get(self.bridge.WORKER)["starts"], [])

    def test_snapshot_to_worker_and_back(self):
        from app.astra_review import snapshot
        from apps.agent.worker import rows

        self.snapshot.side_effect = snapshot
        data = {"groups": [{"id": "private", "units": 1, "item": {"model": "TEST-01"}}]}
        ai = {"photo": "tem", "model": "TEST01", "sn": "SENSITIVE"}
        self.db.execute("UPDATE certificates SET data=?", (json.dumps(data),))
        self.db.execute("UPDATE images SET ai=? WHERE id='a'", (json.dumps(ai),))
        self.clock.return_value += 15
        job = self.start()
        self.assertNotIn("SENSITIVE", json.dumps(job))
        self.assertEqual(rows(job["evidence"]), [[1, 1, 0, 0, 1, 1, 1, 0, 0]])
        self.tick(completed={"id": job["id"], "photos": [1]})
        self.assertEqual(self.status(), {"state": "ready", "result": [1]})

    def test_only_quiet_populated_drafts_after_ocr(self):
        self.pair()
        self.tick()
        for change in ("UPDATE certificates SET status='exported'",
                       "UPDATE certificates SET status='draft', data='{}'",
                       """UPDATE certificates SET data='{"groups":[{}]}', updated_at=?""",
                       "UPDATE images SET status='pending' WHERE id='b'",
                       "UPDATE images SET status='analyzing' WHERE id='b'",
                       "UPDATE images SET purged=1"):
            self.db.execute(change, (self.clock() - 10,) if "?" in change else ())
            self.status()
            self.assertIsNone(self.tick())
            self.clock.return_value += 11
        self.snapshot.assert_not_called()

    def independent_job(self):
        from app.astra_review import snapshot
        self.snapshot.side_effect = snapshot
        data = {"groups": [{"id": "private", "units": 1, "item": {"model": "MX100", "phu_kien": [
            {"key": "a1", "ref": "RX401", "co_tem": True, "sl_moi_may": 1}]}, "cells": {"main": [["c"]]}}],
            "chips": {"c": {"src": "ai", "images": ["a"]}}}
        self.db.execute("UPDATE certificates SET data=?", (json.dumps(data),))
        self.db.execute("UPDATE images SET ai=? WHERE id='a'",
                        (json.dumps({"photo": "khong_sn", "ref": "RX401", "text": "REF RX401"}),))
        self.clock.return_value += 15
        job = self.start()
        self.assertIn("cases", job["evidence"])
        self.assertNotIn("RX401", json.dumps(job))
        self.assertNotIn("private", json.dumps(job))
        return job["id"]

    def test_vote_is_checked_bound_to_photo_and_does_not_mutate_draft(self):
        job = self.independent_job()
        before = self.db.query_one("SELECT data FROM certificates")[0]
        self.db.execute("UPDATE certificates SET updated_at=?", (self.clock(),))
        self.tick(completed={"id": job, "decisions": [[9, 99], [True, 2], [1, 2], [1, 0]]})
        status = self.status()
        self.assertEqual(status["result"], [1])
        self.assertEqual(status["findings"], [dict(image="a", photo=1, group=1, current=1, row=2,
                                                  suggest=True, visual=0, reason="ref")])
        self.assertEqual(self.db.query_one("SELECT data FROM certificates")[0], before)
        self.db.execute("DELETE FROM images WHERE id='a'")
        self.assertNotIn("findings", self.status())

    def test_change_during_independent_review_invalidates_result(self):
        job = self.independent_job()
        self.db.execute("UPDATE images SET status='pending' WHERE id='b'")
        self.tick(completed={"id": job, "decisions": [[1, 2]]})
        self.assertNotIn("findings", self.status())

    def test_redacted_dispatch_filtered_completion_and_content_dedup(self):
        job = self.start()
        self.assertEqual(job, {"id": job["id"], "evidence": self.evidence})
        self.snapshot.assert_called_once_with(self.bridge.config.DATA_DIR / "gskt.db", CID)
        self.assertEqual(self.status(), {"state": "busy", "result": None})
        self.tick("busy", completed={"id": "wrong", "photos": [1]})
        self.assertIsNone(self.status()["result"])
        self.tick(completed={"id": job["id"], "photos": [True, 4.0, 1, 2, 3, 4, 1, "1", 99]})
        self.assertEqual(self.status(), {"state": "ready", "result": [1, 4]})
        self.assertIsNone(self.status("other")["result"])
        self.assertEqual(self.db.query_one("SELECT data FROM certificates")[0], '{"groups":[{"id":"private"}]}')
        self.clock.return_value += 60
        self.tick()
        self.status()
        self.assertIsNone(self.tick())
        self.assertEqual(self.snapshot.call_count, 1)
        self.db.execute("""UPDATE certificates SET data='{"groups":[{}]}'""")
        self.assertIsNone(self.status()["result"])
        self.assertIsNone(self.tick())  # Same redacted evidence, despite the private edit.
        self.assertEqual(self.snapshot.call_count, 2)
        self.assertEqual(self.status()["result"], [1, 4])

    def test_delete_and_edit_during_snapshot(self):
        job = self.start()
        self.db.execute("DELETE FROM images WHERE id='b'")
        self.tick(completed={"id": job["id"], "photos": [4]})
        self.assertIsNone(self.status()["result"])
        self.clock.return_value += 61
        self.tick()
        self.assertIsNone(self.status()["result"])

        def change(*args):
            self.db.execute("UPDATE images SET status='pending'")
            return {**self.evidence, "changed": True}

        self.snapshot.side_effect = change
        self.assertIsNone(self.tick())
        self.assertEqual(self.snapshot.call_count, 2)
        self.assertIsNone(self.status()["result"])

    def test_failed_job_and_rolling_global_limits(self):
        job = self.start()
        self.tick(completed={"id": job["id"], "photos": None})
        self.assertIsNone(self.status()["result"])
        self.db.execute("""INSERT INTO certificates(id,data,created_at,updated_at)
                           SELECT 'other',data,created_at,updated_at FROM certificates""")
        self.db.execute("""INSERT INTO images(id,cert_id,group_id,unit,sha256,status,created_at,updated_at)
                           SELECT 'c','other',group_id,unit,sha256,status,created_at,updated_at FROM images WHERE id='a'""")
        for i in range(1, 21):
            cid = "other" if i % 2 else CID
            self.db.execute("UPDATE certificates SET data=? WHERE id=?", (json.dumps({"groups": [{}], "n": i}), cid))
            self.snapshot.return_value = {**self.evidence, "number": i}
            self.clock.return_value += 30
            self.tick()
            self.status(cid)
            self.assertIsNone(self.tick())
            self.clock.return_value += 30
            job = self.tick()
            if i < 20:
                self.assertIsNotNone(job)
                self.tick(completed={"id": job["id"], "photos": []})
        self.assertIsNone(job)
        self.clock.return_value += 2400
        self.tick()
        self.status()
        self.assertIsNotNone(self.tick())

    def test_snapshot_failure_and_worker_loss(self):
        self.pair()
        self.tick()
        self.status()
        self.snapshot.side_effect = SystemExit("missing draft")
        self.assertEqual(json.loads(self.cli("worker", '{"state":"ready"}\n')[0]), {"job": None})
        self.snapshot.side_effect = None
        self.status()
        job = json.loads(self.cli("worker", '{"state":"ready"}\n')[0])["job"]
        self.clock.return_value += 61
        self.tick(completed={"id": job["id"], "photos": [1]})
        self.assertEqual(self.status(), {"state": "ready", "result": None})
        self.assertIsNone(self.tick())  # Lost job stays reserved.


if __name__ == "__main__":
    unittest.main()
