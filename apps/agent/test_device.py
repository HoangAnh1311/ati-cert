"""No real provider, credentials, browser or network required."""
import asyncio
import hashlib
import json
import unittest
from unittest.mock import Mock, patch

from apps.agent import background, device, worker

ORIGIN = "https://example.test"


class DeviceTests(unittest.IsolatedAsyncioTestCase):
    def test_only_https_origins_and_no_redirects(self):
        self.assertEqual(device.site(ORIGIN + "/#/cert/123/4"), ORIGIN)
        for url in ("http://example.test", "https://id@example.test", "file:///path", "https://a\\@b"):
            with self.assertRaises(ValueError):
                device.site(url)
        with patch.object(device.http.client, "HTTPSConnection") as client:
            conn = client.return_value
            conn.getresponse.return_value.status = 302
            with self.assertRaises(OSError):
                device.post(ORIGIN, "private", "poll")
            conn.request.assert_called_once()
            method, path, body, headers = conn.request.call_args.args
            self.assertEqual((method, path), ("POST", "/api/astra/device"))
            self.assertEqual(json.loads(body), {"action": "poll"})
            self.assertEqual(headers["Authorization"], "Bearer private")
            conn.close.assert_called_once()

    async def test_confirm_before_detaching_and_never_pass_key_to_browser(self):
        calls = []
        def reply(origin, token, action, **fields):
            calls.append(action)
            return {"state": "connected" if len(calls) == 3 else "pending"}

        with patch.object(background, "status", return_value={"state": "offline"}), \
                patch.object(worker, "logged_in", return_value=True), \
                patch.object(device.webbrowser, "open", return_value=True) as browser, \
                patch.object(device, "post", side_effect=reply), patch.object(asyncio, "sleep"), \
                patch.object(background, "start") as start, patch("builtins.print") as log:
            await device.connect("claude", ORIGIN)
        self.assertEqual(calls, ["begin", "poll", "poll"])
        start.assert_called_once()
        origin, provider, key = start.call_args.args
        self.assertEqual((origin, provider), (ORIGIN, "claude"))
        digest = hashlib.sha256(key.encode()).hexdigest()
        browser.assert_called_once_with(f"{ORIGIN}/#/connect/claude/{digest}")
        self.assertIn(digest[:8].upper(), str(log.call_args_list))
        self.assertNotIn(key, str(log.call_args_list))

    async def test_revoked_or_already_running_never_spawns(self):
        with patch.object(background, "status", side_effect=[{"state": "busy", "provider": "codex"},
                                                             {"state": "offline"}]), \
                patch.object(worker, "logged_in", return_value=True), \
                patch.object(device.webbrowser, "open", return_value=True), \
                patch.object(device, "post", side_effect=[{"state": "pending"}, device.Revoked(), {}]) as post, \
                patch.object(background, "start") as start, patch("builtins.print"):
            await device.connect("codex", ORIGIN)
            post.assert_not_called()
            with self.assertRaises(ValueError):
                await device.connect("codex", ORIGIN)
            start.assert_not_called()
            self.assertEqual(post.call_args.args[2], "close")

    async def test_bound_job_survives_connection_loss_and_revocation_stops_polling(self):
        job = {"id": "case", "evidence": {"cases": []}}
        states = Mock()
        messages = []
        async def send(fn, origin, token, action, **message):
            messages.append(message)
            if len(messages) == 1:
                return {"job": job}
            if len(messages) == 2:
                raise OSError
            if len(messages) == 3:
                return {"job": None}
            raise device.Revoked

        yield_once = asyncio.sleep
        async def tick(_):
            await yield_once(0)

        with patch.object(asyncio, "to_thread", side_effect=send), patch.object(asyncio, "sleep", side_effect=tick), \
                patch.object(worker, "review", return_value={"decisions": []}) as review:
            await device.serve(ORIGIN, "codex", "private", lambda: False, states)
        review.assert_awaited_once_with(job["evidence"], "codex", policy=worker.load_policy())
        self.assertEqual(messages[1]["completed"], {"id": "case", "decisions": []})
        self.assertEqual(messages[1], messages[2])
        self.assertNotIn("completed", messages[-1])
        self.assertEqual([c.args[0] for c in states.call_args_list], ["busy", "disconnected", "ready"])
