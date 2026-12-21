"""ATICert terminal worker. Python 3.9+, OpenSSH and the signed-in agent CLI."""
import argparse
import asyncio
import json
import os
import re
import shlex
import sys
import time
from pathlib import Path
from subprocess import DEVNULL, PIPE, STDOUT

ROOT = Path(__file__).resolve().parents[2]


def bridge(command):
    host = os.environ.get("GSKT_SSH_HOST", "gskt")
    path = os.environ.get("GSKT_REMOTE_DIR", "~/codes/GSKT")
    if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_@.-]*", host):
        raise ValueError("Set GSKT_SSH_HOST to an SSH alias or user@host.")
    if not path.startswith(("/", "~/")) or any(c in path for c in "\r\n\0"):
        raise ValueError("GSKT_REMOTE_DIR must start with / or ~/ on the server.")
    folder = '"$HOME"/' + shlex.quote(path[2:]) if path.startswith("~/") else shlex.quote(path)
    return ("ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
            "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=2", host,
            f"cd {folder} && PYTHONPATH=apps/api .venv/bin/python -Bu -m app.astra {shlex.quote(command)}")


AGENT = (
    "agent", "--workspace", str(ROOT), "--print", "--mode", "ask",
    "--sandbox", "enabled", "--model", "gpt-6.3-astra-high", "--output-format", "json",
)
PROMPT = """Use only the following numeric evidence. No tools, files, commands or edits.
Prioritize up to five distinct photo numbers for manual review, strongest first.
Each candidate is eligible, has a serial number and a unique REF match.
Rows: [photo, group, accessory (0=main), has EXIF, assigned to group,
optional expected quantity, placed serial count, draft serial count].
Favor matching rows with shortages. Draft counts are not placements. Missing last
three fields means unknown, not zero. Photo order without EXIF is uncertain.
Return only JSON {"photos":[...]} with listed photo numbers, or {"photos":[]}.
"""


def rows(evidence):
    """Join locally on synthetic row labels; never interpolate server strings."""
    candidates = evidence["step3"]["candidates"]
    sample = evidence["step4"]["sample"]
    if not all(isinstance(items, list) and len(items) <= 30 for items in (candidates, sample)):
        raise ValueError
    counts = {}
    for item in sample:
        values = [item["expected"], item["placed"], item["draft"]]
        if not all(type(n) in (int, float) and 0 <= n <= 10**9 for n in values):
            raise ValueError
        counts[item["row"]] = values
    result = []
    for c in candidates:
        if c["eligible"] is not True or c["has_sn"] is not True:
            continue
        if type(c["match_count"]) is not int or c["match_count"] != 1:
            continue
        photo = c["photo"]
        if type(photo) is not int or not 1 <= photo <= 10**9:
            raise ValueError
        label, = c["matches"]
        match = re.fullmatch(r"G([1-9][0-9]{0,8})\.(?:M|A([1-9][0-9]{0,8}))", label)
        if not match or c["machine"] not in (None, "G" + match[1]):
            raise ValueError
        result.append([photo, int(match[1]), int(match[2] or 0), int(c["exif"] is True),
                       int(c["machine"] is not None), *counts.get(label, [])])
    return result


async def stop(process):
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
    await process.wait()


async def cli(argv, timeout, stderr=DEVNULL):
    process = await asyncio.create_subprocess_exec(
        *argv, cwd=ROOT, stdin=DEVNULL, stdout=PIPE, stderr=stderr)
    try:
        out, _ = await asyncio.wait_for(process.communicate(), timeout)
        if process.returncode:
            raise OSError
        return out.decode()
    finally:
        await stop(process)


async def logged_in():
    try:
        status = await cli(("agent", "status"), 8, STDOUT)
        status = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", status)
        return bool(re.search(r"(?im)^[^\w\n]*(?:logged in|authenticated) (?:as|via|with) \S", status))
    except (OSError, asyncio.TimeoutError, UnicodeError):
        return False


async def review(evidence):
    try:
        data = rows(evidence)
        if not data:
            return []
        allowed = {row[0] for row in data}
        reply = json.loads(await cli((*AGENT, PROMPT + json.dumps(data)), 120))
        if (reply["type"] != "result" or reply["subtype"] != "success"
                or reply["is_error"] is not False):
            return None
        result = json.loads(reply["result"])
        photos = result["photos"]
        if (list(result) == ["photos"] and isinstance(photos, list) and len(photos) <= 5
                and all(type(p) is int and p in allowed for p in photos)
                and len(set(photos)) == len(photos)):
            return photos
    except (OSError, asyncio.TimeoutError, KeyError, TypeError, ValueError, RecursionError):
        pass
    return None


async def exchange(ssh, message):
    ssh.stdin.write(json.dumps(message).encode() + b"\n")
    await ssh.stdin.drain()
    line = await ssh.stdout.readline()
    if not line.endswith(b"\n"):
        raise ConnectionError
    job = json.loads(line)["job"]
    if job is not None:
        if (message["state"] != "ready" or not isinstance(job["id"], str)
                or not 1 <= len(job["id"]) <= 128 or "evidence" not in job):
            raise ValueError
    return job


async def main():
    transport = bridge("worker")
    ssh = task = completed = None
    available = False
    check_at = 0
    previous, heartbeat = "", "--:--:--"
    labels = {"ready": "Ready", "busy": "Reviewing", "error": "CLI or login error"}
    print("ATICert · GPT-6.3 Astra High · Press Ctrl-C to stop")
    try:
        while True:
            if task and task.done():
                photos = task.result()
                completed = {"id": job_id, "photos": photos}
                task = None
                if photos is None:
                    available, check_at = False, time.monotonic() + 60
            if not task and time.monotonic() >= check_at:
                available = await logged_in()
                check_at = time.monotonic() + (300 if available else 60)
            state = "busy" if task else "ready" if available else "error"
            message = {"state": state}
            if completed:
                message["completed"] = completed
            try:
                if ssh is None:
                    ssh = await asyncio.create_subprocess_exec(
                        *transport, cwd=ROOT, stdin=PIPE, stdout=PIPE, stderr=DEVNULL)
                job = await asyncio.wait_for(exchange(ssh, message), 15)
                heartbeat = time.strftime("%H:%M:%S")
                # Retain the completion across disconnects until a valid reply.
                completed = None
                if job:
                    job_id = job["id"]
                    task = asyncio.create_task(review(job["evidence"]))
                label = labels["busy" if task else state]
            except (OSError, asyncio.TimeoutError, KeyError, TypeError, ValueError, RecursionError):
                if ssh:
                    await stop(ssh)
                    ssh = None
                label = "Disconnected, retrying"
            if previous and previous != label:
                print()
            print(f"\r{label:<28} · Last heartbeat: {heartbeat}", end="", flush=True)
            previous = label
            await asyncio.sleep(8)
    finally:
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if ssh:
            await stop(ssh)


async def control(command):
    if command == "run":
        await main()
        return
    if command == "pair":
        url = os.environ.get("GSKT_PUBLIC_URL", "").rstrip("/")
        if not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?", url):
            raise ValueError("Set GSKT_PUBLIC_URL to the web app's HTTPS origin before pairing.")
        token = (await cli(bridge("pair"), 20)).strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            raise ValueError("The server did not return a valid pairing link.")
        print(f"{url}/#/pair/{token}")
        return
    if command == "doctor":
        if not await logged_in():
            raise ValueError("CLI sign-in not detected. Run agent status, then agent login.")
        print("CLI is signed in.")
    reply = json.loads(await cli(bridge("status"), 20))
    state = reply["state"]
    if state not in ("ready", "busy", "offline", "error"):
        raise ValueError("Invalid status response.")
    if command == "doctor":
        print("Connected to the server over SSH.")
    print(json.dumps({"state": state, "age_s": reply.get("age_s")}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", default="run", choices=("run", "status", "doctor", "pair"))
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        asyncio.run(control(parser.parse_args().command))
    except KeyboardInterrupt:
        print("\nStopped.")
    except (OSError, asyncio.TimeoutError, KeyError, TypeError, json.JSONDecodeError):
        sys.exit("Server connection failed. Check OpenSSH, GSKT_SSH_HOST and GSKT_REMOTE_DIR.")
    except ValueError as exc:
        sys.exit(str(exc))
