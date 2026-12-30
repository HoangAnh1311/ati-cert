"""Pair a local reviewer with one browser. Only outbound HTTPS, no local server."""
import asyncio
import hashlib
import http.client
import json
import os
import re
import secrets
import sys
import time
import webbrowser

from . import worker


class Revoked(Exception):
    pass


def site(url):
    url = (url or os.getenv("ATICERT_URL") or os.getenv("GSKT_PUBLIC_URL") or "").strip()
    if not url and sys.stdin.isatty():
        url = input("Paste the HTTPS address of your ATICert web app: ").strip()
    # Accept the browser's current route, but never forward its query or fragment.
    match = re.fullmatch(r"(https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?)(?:/.*)?", url)
    if not match:
        raise ValueError("Enter the ATICert web address with --url https://your-host")
    return match[1].lower()


def post(origin, token, action, **fields):
    # HTTPSConnection checks the certificate and does not follow redirects.
    connection = http.client.HTTPSConnection(origin[len("https://"):], timeout=15)
    try:
        connection.request("POST", "/api/astra/device", json.dumps(dict(action=action, **fields)),
                           {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status in (401, 403):
            raise Revoked
        if response.status != 200:
            raise OSError(f"ATICert returned HTTP {response.status}")
        data = response.read(65537)
        if len(data) > 65536:
            raise ValueError("Unexpected ATICert response size")
        result = json.loads(data)
        if not isinstance(result, dict):
            raise ValueError("Unexpected ATICert response")
        return result
    finally:
        connection.close()


def close(origin, token):
    try:
        post(origin, token, "close")
    except (OSError, http.client.HTTPException, Revoked, ValueError):
        pass


async def check_login(provider):
    if provider not in ("codex", "claude"):
        raise ValueError("Choose codex or claude.")
    if not await worker.logged_in(provider):
        name, login = worker.PROVIDERS[provider]
        raise ValueError(f"Install {name} and sign in with `{login}`.")


async def connect(provider, url=None):
    from . import background

    current = background.status()
    if current["state"] != "offline":
        print(f"Already running: {current['provider']} ({current['state']}). Use stop before reconnecting.")
        return
    await check_login(provider)
    origin = site(url)
    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode()).hexdigest()
    started = False
    try:
        begin = await asyncio.to_thread(post, origin, token, "begin", provider=provider)
        if begin.get("state") != "pending":
            raise ValueError("This server does not support local reviewers.")
        link = f"{origin}/#/connect/{provider}/{digest}"
        print(f"Confirm {worker.PROVIDERS[provider][0]} at {origin} only if the code is {digest[:8].upper()}.",
              flush=True)
        if not webbrowser.open(link):
            print(f"Open this private link within 5 minutes: {link}", flush=True)
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            reply = await asyncio.to_thread(post, origin, token, "poll")
            if reply.get("state") == "connected":
                background.start(origin, provider, token)
                started = True
                print("ATICert reviewer started in the background. You can close this terminal.")
                return
            await asyncio.sleep(2)
        raise ValueError("Confirmation expired. Run the command again.")
    except Revoked:
        raise ValueError("Confirmation expired or was declined.") from None
    except (OSError, http.client.HTTPException, json.JSONDecodeError):
        raise ValueError("Cannot reach the ATICert reviewer. Check the site URL and server version.") from None
    finally:
        if not started:
            await asyncio.to_thread(close, origin, token)


async def serve(origin, provider, token, stopped, report):
    """Keep heartbeats live during model calls. Only validated numeric evidence enters the CLI."""
    policy = worker.load_policy()
    task = completed = None
    available, check_at = True, time.monotonic() + 300
    starts = []
    expires = time.monotonic() + 30 * 86400
    try:
        while not stopped() and time.monotonic() < expires:
            now = time.monotonic()
            if task and task.done():
                result = task.result()
                completed = {"id": job_id, **(result if isinstance(result, dict) else {"photos": result})}
                task = None
                if result is None:
                    available, check_at = False, now + 60
            if not task and now >= check_at:
                available = await worker.logged_in(provider)
                check_at = now + (300 if available else 60)
            state = "busy" if task else "ready" if available else "error"
            message = {"state": state}
            if completed:
                message["completed"] = completed
            try:
                reply = await asyncio.to_thread(post, origin, token, "tick", **message)
                job = worker.checked_job(reply, message)
                completed = None
                if job and not stopped():
                    now = time.monotonic()
                    starts = [stamp for stamp in starts if now - stamp < 3600]
                    # Enforce the spend limit locally too, independent of the server.
                    if len(starts) >= 20 or (starts and now - starts[-1] < 59):
                        completed = {"id": job["id"], "photos": None}
                    else:
                        starts.append(now)
                        job_id = job["id"]
                        task = asyncio.create_task(worker.review(job["evidence"], provider, policy=policy))
                report("busy" if task else state)
            except Revoked:
                return
            except (OSError, http.client.HTTPException, KeyError, ValueError, TypeError, RecursionError):
                report("disconnected")
            for _ in range(16):
                if stopped():
                    break
                await asyncio.sleep(0.5)
    finally:
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if stopped():
            await asyncio.to_thread(close, origin, token)
