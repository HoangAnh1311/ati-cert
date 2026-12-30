"""Offline: .venv/bin/python -B -m unittest discover -s apps/agent"""
import asyncio
import json
import os
import unittest
from unittest.mock import AsyncMock, Mock, patch

if __package__:
    from . import worker
else:
    import worker


def candidate(photo, **changes):
    return dict({"photo": photo, "eligible": True, "has_sn": True, "exif": True,
                 "machine": "G2", "match_count": 1, "matches": ["G2.A3"]}, **changes)


def evidence(*candidates):
    return {"step3": {"candidates": list(candidates), "notes": "PRIVATE"},
            "step4": {"sample": [{"row": "G2.A3", "expected": 3.5, "placed": 1, "draft": 2}]}}


def response(photos, error=False):
    return json.dumps({"type": "result", "subtype": "success", "is_error": error,
                       "result": json.dumps({"photos": photos}), "session_id": "PRIVATE"})


def connection(*lines):
    ssh = Mock(returncode=None, wait=AsyncMock())
    ssh.stdin.drain = AsyncMock()
    ssh.stdout.readline = AsyncMock(side_effect=lines)
    return ssh


class TestWorker(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        spawn = patch.object(asyncio, "create_subprocess_exec")
        self.spawn = spawn.start()
        self.addCleanup(spawn.stop)

    async def test_only_validated_numbers_reach_single_prompt(self):
        data = evidence(candidate(1), candidate(2, eligible=1), candidate(3, has_sn=False),
                        candidate(4, match_count=2), candidate(5, matches=["G1.M"],
                                                              machine=None, exif=False))
        with patch.object(worker, "cli", return_value=response([5, 1])) as cli:
            self.assertEqual(await worker.review(data), [5, 1])
            cli.assert_awaited_once_with((*worker.AGENT, worker.PROMPT +
                                          "[[1, 2, 3, 1, 1, 1, 3.5, 1, 2], [5, 1, 0, 0, 0, 1]]"), 120)
        self.assertEqual(worker.AGENT[2], str(worker.ROOT))

    async def test_verified_label_without_serial_is_reviewable(self):
        data = evidence(candidate(3, has_sn=False, has_metadata=True, lot="PRIVATE"))
        self.assertEqual(worker.rows(data), [[3, 2, 3, 1, 1, 0, 3.5, 1, 2]])

    async def test_independent_review_uses_skill_and_bounded_choices(self):
        batch = [[3, 1, 0, 2, 2, 0, 1, 1, 0, 0, 1, [[2, 0, 1, 0, 80, 10, 0, 1]], 1]]
        data = {"cases": batch, "extra": "PRIVATE"}
        for votes in ([[3, 2]], [[3, 0]], [], [[3, 99]], [[9, 2]], [[True, 0]], [[3, 2], [3, 0]]):
            reply = dict(type="result", subtype="success", is_error=False, result=json.dumps({"decisions": votes}))
            with patch.object(worker, "cli", return_value=json.dumps(reply)) as cli:
                result = await worker.review(data)
                self.assertEqual(result, {"decisions": votes} if votes in ([[3, 2]], [[3, 0]], []) else None)
                prompt = cli.await_args.args[0][-1]
                self.assertIn("Act as a second reviewer", prompt)
                self.assertNotIn("PRIVATE", prompt)
                self.assertNotIn("worker.py status", prompt)
        batch[0][11][0][3] = "PRIVATE"
        self.assertIsNone(await worker.review(data))
        self.spawn.assert_not_called()

    async def test_skip_empty_or_invalid_evidence_without_spending(self):
        self.assertEqual(await worker.review(evidence(candidate(1, has_sn=False))), [])
        for bad in (candidate(True), candidate("1"), candidate(1, matches=["G2.A3;PRIVATE"]),
                    candidate(1, machine="G3")):
            self.assertIsNone(await worker.review(evidence(bad)))
        data = evidence(candidate(1))
        data["step4"]["sample"][0]["placed"] = "PRIVATE"
        self.assertIsNone(await worker.review(data))
        self.spawn.assert_not_called()

    async def test_reject_ungrounded_or_failed_results(self):
        data = evidence(*(candidate(i) for i in range(1, 7)), candidate(7, eligible=False))
        for answer in (response([7]), response([True]), response(["1"]), response([1, 1]),
                       response([1, 2, 3, 4, 5, 6]), response([1], error=True), "not JSON"):
            with patch.object(worker, "cli", return_value=answer):
                self.assertIsNone(await worker.review(data))

    async def test_conservative_status(self):
        for status, valid in (("\033[32m✓ Logged in as PRIVATE\033[0m", True),
                              ("Not logged in", False), ("", False), ("unknown", False)):
            with patch.object(worker, "cli", return_value=status) as cli:
                self.assertEqual(await worker.logged_in(), valid)
                cli.assert_awaited_once_with(("agent", "status"), 8, worker.STDOUT)
        with patch.object(worker, "cli", side_effect=FileNotFoundError):
            self.assertFalse(await worker.logged_in())

    async def test_provider_login_checks(self):
        for provider, command, valid, invalid in (
                ("codex", ("codex", "login", "status"), "Logged in using ChatGPT", "Not logged in"),
                ("claude", ("claude", "auth", "status", "--json"), '{"loggedIn":true}', '{"loggedIn":"false"}')):
            with patch.object(worker, "cli", side_effect=[valid, invalid, FileNotFoundError()]) as cli:
                self.assertTrue(await worker.logged_in(provider))
                self.assertFalse(await worker.logged_in(provider))
                self.assertFalse(await worker.logged_in(provider))
                self.assertTrue(all(c.args[0] == command for c in cli.await_args_list))
                self.assertTrue(all(c.kwargs["cwd"] is None for c in cli.await_args_list))

    async def test_provider_stdin_and_decision_validation(self):
        batch = [[3, 1, 0, 2, 2, 0, 1, 1, 0, 0, 1, [[2, 0, 1, 0, 80, 10, 0, 1]], 1]]
        data = {"cases": batch, "private": "PRIVATE"}
        for provider, command in (("codex", worker.CODEX), ("claude", worker.CLAUDE)):
            for target in (2, 42):
                decisions = {"decisions": [[3, target]]}
                text = json.dumps(decisions)
                if provider == "claude":
                    text = json.dumps(dict(type="result", subtype="success", is_error=False, result=text))
                with patch.object(worker, "cli", return_value=text) as cli:
                    self.assertEqual(await worker.review(data, provider), decisions if target == 2 else None)
                    cli.assert_awaited_once()
                    self.assertEqual(cli.await_args.args, (command, 120))
                    self.assertNotEqual(cli.await_args.kwargs["cwd"], worker.ROOT)
                    self.assertEqual(cli.await_args.kwargs["prompt"], worker.review_prompt(batch)[0])
            with patch.object(worker, "cli", side_effect=OSError) as cli:
                self.assertIsNone(await worker.review(data, provider))
                cli.assert_awaited_once()

    async def test_timeout_terminates_cli(self):
        process = self.spawn.return_value = Mock(returncode=None, wait=AsyncMock())
        process.communicate = AsyncMock(side_effect=asyncio.TimeoutError)
        self.assertIsNone(await worker.review(evidence(candidate(1))))
        process.kill.assert_called_once()
        process.wait.assert_awaited_once()

    async def test_idle_rechecks_login_without_starting_reviews(self):
        ssh = self.spawn.return_value = connection(*[b'{"job":null}\n'] * 4)
        clock = Mock()
        clock.monotonic.return_value = 1

        async def tick(seconds):
            if ssh.stdin.write.call_count == 4:
                raise asyncio.CancelledError
            clock.monotonic.return_value += 60 if ssh.stdin.write.call_count == 2 else seconds

        with patch.object(worker, "logged_in", side_effect=[False, True]) as status, \
                patch.object(worker, "time", clock), patch("builtins.print"), \
                patch.object(asyncio, "sleep", side_effect=tick):
            with self.assertRaises(asyncio.CancelledError):
                await worker.main()
        self.assertEqual(status.await_count, 2)
        self.assertEqual([json.loads(c.args[0])["state"] for c in ssh.stdin.write.call_args_list],
                         ["error", "error", "ready", "ready"])
        self.spawn.assert_awaited_once()

    async def test_busy_heartbeat_and_reconnect_resend_only_completion(self):
        job = {"id": "PRIVATE", "evidence": evidence(candidate(1))}
        idle = b'{"job":null}\n'
        first = connection(json.dumps({"job": job}).encode() + b"\n", idle, b"")
        second = connection(idle, idle)
        self.spawn.side_effect = [first, second]
        release = asyncio.Event()
        sleeps = []

        async def review(data, provider):
            await release.wait()
            return [1]

        async def tick(seconds):
            sleeps.append(seconds)
            if len(sleeps) == 2:
                release.set()
            if len(sleeps) == 5:
                raise asyncio.CancelledError
            await yield_once(0)

        yield_once = asyncio.sleep
        with patch.object(worker, "logged_in", return_value=True) as status, \
                patch.object(worker, "review", side_effect=review) as run, \
                patch.object(asyncio, "sleep", side_effect=tick), patch("builtins.print") as log:
            with self.assertRaises(asyncio.CancelledError):
                await worker.main("codex")
        self.assertNotIn("PRIVATE", str(log.call_args_list))
        self.assertEqual(sleeps, [8] * 5)
        self.assertEqual([call.args for call in self.spawn.await_args_list], [worker.bridge("worker")] * 2)
        status.assert_awaited_once_with("codex")
        run.assert_awaited_once_with(job["evidence"], "codex")
        done = {"state": "ready", "completed": {"id": "PRIVATE", "photos": [1]}}
        messages = [json.loads(call.args[0]) for ssh in (first, second)
                    for call in ssh.stdin.write.call_args_list]
        self.assertEqual(messages, [{"state": "ready"}, {"state": "busy"}, done, done,
                                    {"state": "ready"}])
        for ssh in (first, second):
            ssh.kill.assert_called_once()

    async def test_portable_cli_and_private_pairing(self):
        with patch.dict(os.environ, {"GSKT_SSH_HOST": "ops@host", "GSKT_REMOTE_DIR": "~/ATI Cert",
                                     "GSKT_PUBLIC_URL": "https://example.test/"}):
            self.assertEqual(worker.bridge("status")[-2], "ops@host")
            self.assertIn('cd "$HOME"/\'ATI Cert\'', worker.bridge("status")[-1])
            with patch.object(worker, "cli", return_value="X" * 43) as run, patch("builtins.print") as log:
                await worker.control("pair")
                log.assert_called_once_with("https://example.test/#/pair/" + "X" * 43)
                os.environ["GSKT_PUBLIC_URL"] = "http://example.test"
                with self.assertRaises(ValueError):
                    await worker.control("pair")
                run.assert_awaited_once()
            os.environ["GSKT_SSH_HOST"] = "-invalid"
            with self.assertRaises(ValueError):
                worker.bridge("worker")

    async def test_failed_review_reports_null_without_retry(self):
        line = json.dumps({"job": {"id": "x", "evidence": {}}}).encode() + b"\n"
        ssh = self.spawn.return_value = connection(line, b'{"job":null}\n')
        yield_once = asyncio.sleep

        async def tick(seconds):
            if ssh.stdin.write.call_count == 2:
                raise asyncio.CancelledError
            await yield_once(0)

        with patch.object(worker, "logged_in", return_value=True), patch("builtins.print"), \
                patch.object(asyncio, "sleep", side_effect=tick):
            with self.assertRaises(asyncio.CancelledError):
                await worker.main()
        self.assertEqual(json.loads(ssh.stdin.write.call_args.args[0]),
                         {"state": "error", "completed": {"id": "x", "photos": None}})
        self.spawn.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
