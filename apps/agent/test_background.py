"""Offline tests: children import only a synthetic device from a temporary package."""
import os
import secrets
import shutil
import subprocess
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

if __package__:
    from . import background
else:
    import background


ORIGIN = "https://review.example.test"
DEVICE = """
import asyncio, os, sys, time
from pathlib import Path

async def serve(origin, provider, token, stopped, report):
    assert origin == 'https://review.example.test' and provider in ('codex', 'claude')
    assert len(token) == 43 and all(token not in s for s in (*sys.argv, *os.environ.values()))
    assert sys.stdin.buffer.read() == b''
    assert sys.flags.isolated and sys.flags.no_site
    if os.name == 'posix':
        assert os.getsid(0) == os.getpid()
    deadline = time.monotonic() + 15
    while not stopped() and Path('connecting').exists() and time.monotonic() < deadline:
        await asyncio.sleep(0.02)
    report('ready')
    while not stopped() and time.monotonic() < deadline:
        if Path('crash').exists():
            os._exit(3)
        if Path('revoked').exists():
            return
        if Path('review').exists():
            report('busy')
        await asyncio.sleep(0.02)
    if stopped():
        Path('stopped').touch()
"""


class TestBackground(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name).resolve()
        self.folder = home / ".aticert"
        self.root = home / "synthetic package"
        agent = self.root / "apps" / "agent"
        agent.mkdir(parents=True)
        shutil.copyfile(background.__file__, agent / "background.py")
        self.device = agent / "device.py"
        self.device.write_text(DEVICE, encoding="utf-8")
        self.token = secrets.token_urlsafe(32)
        self.children = []
        popen = subprocess.Popen

        def spawn(*args, **kwargs):
            child = popen(*args, **kwargs)
            self.children.append(child)
            return child

        for mock in (patch.object(Path, "home", return_value=home),
                     patch.object(background, "_ROOT", self.root),
                     patch.object(subprocess, "Popen", side_effect=spawn)):
            mock.start()
            self.addCleanup(mock.stop)
        self.addCleanup(self.shutdown)

    def shutdown(self):
        background.stop()
        for child in self.children:
            child.wait(timeout=5)

    def wait_state(self, state):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            info = background.status()
            if info["state"] == state:
                return info
            time.sleep(0.02)
        self.fail(f"Expected {state}, got {background.status()}")

    def test_detached_private_lifecycle(self):
        self.assertFalse(background.stop())
        connecting = self.folder / "connecting"
        connecting.touch()
        background.start(ORIGIN, "claude", self.token)
        self.assertEqual(background.status()["state"], "disconnected")
        connecting.unlink()
        info = self.wait_state("ready")
        self.assertEqual(info, dict(state="ready", origin=ORIGIN, provider="claude", age_s=info["age_s"]))
        self.assertGreaterEqual(info["age_s"], 0)
        if os.name == "posix":
            self.assertEqual(self.folder.stat().st_mode & 0o777, 0o700)
        for path in self.folder.iterdir():
            self.assertNotIn(self.token.encode(), path.read_bytes())
        shutil.rmtree(self.root)  # The npx package need not remain the child's cwd.
        (self.folder / "review").touch()
        self.wait_state("busy")
        self.assertTrue(background.stop())
        self.assertEqual(self.children[0].wait(timeout=5), 0)
        self.assertTrue((self.folder / "stopped").exists())
        self.assertEqual(background.status(), dict(state="offline", origin=None, provider=None, age_s=None))

    def test_simultaneous_starts_only_acknowledge_owner(self):
        def start(provider):
            try:
                background.start(ORIGIN, provider, self.token)
                return provider
            except ValueError as exc:
                self.assertIn("already running", str(exc))

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(start, ("codex", "claude")))
        self.assertCountEqual(results, [None, self.wait_state("ready")["provider"]])

    def test_crash_leaves_no_live_lock_and_revoke_returns_normally(self):
        background.start(ORIGIN, "codex", self.token)
        self.wait_state("ready")
        crash = self.folder / "crash"
        crash.touch()
        self.assertEqual(self.children[0].wait(timeout=5), 3)
        self.assertTrue((self.folder / background._HEARTBEAT).exists())
        self.assertEqual(background.status()["state"], "offline")
        self.assertFalse(background.stop())
        crash.unlink()
        background.start(ORIGIN, "claude", self.token)
        self.assertEqual(self.wait_state("ready")["provider"], "claude")
        (self.folder / "revoked").touch()
        self.assertEqual(self.children[1].wait(timeout=5), 0)
        self.assertEqual(background.status()["state"], "offline")

    def test_failed_start_is_not_acknowledged(self):
        self.device.write_text("async def serve(*args): raise ValueError('no policy')", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "failed to start"):
            background.start(ORIGIN, "codex", self.token)
        self.assertEqual(background.status()["state"], "offline")

    def test_invalid_public_fields_do_not_reach_disk(self):
        for origin, provider in ((ORIGIN + "?device=" + self.token, "codex"), (ORIGIN, self.token)):
            with self.assertRaises(ValueError) as exc:
                background.start(origin, provider, self.token)
            self.assertNotIn(self.token, str(exc.exception))
        self.assertFalse(self.children)

    def test_timeout_only_terminates_unacknowledged_child(self):
        self.device.write_text("import time; time.sleep(15)", encoding="utf-8")
        with patch.object(background, "_START_TIMEOUT", 0.1):
            with self.assertRaisesRegex(ValueError, "Timed out"):
                background.start(ORIGIN, "codex", self.token)
        self.assertIsNotNone(self.children[0].poll())
        self.assertEqual(background.status()["state"], "offline")
