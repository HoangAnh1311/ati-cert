"""Check project and user installs without starting a real reviewer."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

from apps.agent import __main__ as entry


@patch("builtins.print")
class TestInstall(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        root = patch.object(entry.worker, "ROOT", self.root)
        root.start()
        self.addCleanup(root.stop)
        self.codex = self.root / ".agents/skills/aticert-review/SKILL.md"
        self.claude = self.root / ".claude/skills/aticert-review/SKILL.md"

    def test_one_command_is_offline_and_repeatable(self, log):
        with patch.object(entry.worker, "control") as control:
            entry.main(["install"])
            with patch.object(Path, "write_text", side_effect=AssertionError):
                entry.main(["install"])
            control.assert_not_called()
        for name, path in (("codex", self.codex), ("claude", self.claude)):
            text = path.read_text(encoding="utf-8")
            self.assertIn("name: aticert-review", text)
            self.assertIn("python3 -m apps.agent status", text)
            self.assertIn("apps.agent run " + name, text)
            self.assertIn("Act as a second reviewer", text)
            self.assertEqual("disable-model-invocation: true" in text, name == "claude")
        self.assertIn("allow_implicit_invocation: false", (self.codex.parent / "agents/openai.yaml").read_text())

    def test_preflight_protects_local_edits(self, log):
        entry.install("claude")
        self.assertFalse(self.codex.exists())
        changed = self.claude.read_text(encoding="utf-8").replace("ATICert reviewer", "custom reviewer")
        self.claude.write_text(changed, encoding="utf-8")
        with self.assertRaises(ValueError):
            entry.install()
        self.assertFalse(self.codex.exists())
        self.assertEqual(self.claude.read_text(encoding="utf-8"), changed)

    def test_user_skills_need_no_checkout(self, log):
        home = self.root / "new home"
        home.mkdir()
        with patch.object(Path, "home", return_value=home), patch.object(entry.worker, "control") as control:
            entry.main(["install", "--user"])
            entry.main(["install", "--user"])
            control.assert_not_called()
        for provider, path in (("codex", self.codex), ("claude", self.claude)):
            self.assertFalse(path.exists())
            text = (home / path.relative_to(self.root)).read_text(encoding="utf-8")
            self.assertIn(entry.NPX + " status", text)
            self.assertIn(entry.NPX + " run " + provider, text)
            self.assertNotIn("apps.agent", text)
            self.assertNotIn("project root", text)

    def test_refuses_linked_install_directory(self, log):
        destination = self.root / "elsewhere"
        destination.mkdir()
        try:
            (self.root / ".agents").symlink_to(destination, target_is_directory=True)
        except OSError:
            self.skipTest("Link creation unavailable")
        with self.assertRaises(ValueError):
            entry.install()
        self.assertEqual(list(destination.iterdir()), [])

    def test_install_run_checks_status_before_starting(self, log):
        for state in ("ready", "busy", "error", "offline"):
            with patch.object(entry.worker, "control", return_value=state) as control:
                entry.main(["install", "codex", "--run"])
                expected = [call("doctor", "codex")]
                if state == "offline":
                    expected.append(call("run", "codex"))
                self.assertEqual(control.await_args_list, expected)
        self.assertTrue(self.codex.exists())
        self.assertFalse(self.claude.exists())
