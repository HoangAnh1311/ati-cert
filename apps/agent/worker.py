"""ATICert terminal worker. Python 3.9+, OpenSSH and one signed-in reviewer CLI."""
import argparse
import asyncio
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
import time
from pathlib import Path
from subprocess import DEVNULL, PIPE, STDOUT

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / ".cursor" / "skills" / "aticert-review" / "SKILL.md"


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
PROVIDERS = {
    "cursor": ("GPT-6.3 Astra High", "agent login"),
    "codex": ("Codex", "codex login"),
    "claude": ("Claude Code", "claude auth login"),
}
CODEX = ("codex", "exec", "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only",
         "--ignore-user-config", "--color", "never", "-")
CLAUDE = ("claude", "--print", "--output-format", "json", "--tools", "", "--strict-mcp-config",
          "--disable-slash-commands", "--no-session-persistence")
PROMPT = """Use only the following numeric evidence. No tools, files, commands or edits.
Prioritize up to five distinct photo numbers for manual review, strongest first.
Candidates are unassigned photos with a unique product match. Each physical label is a separate
observation with at most one value per field. A label may have only REF, LOT, Model or manufacture
year. SN is optional. Shared REF, LOT, Model or SN alone does not prove two labels are the same.
Only rank the supplied evidence; do not infer missing codes, pairings or serials.
Rows: [photo, group, accessory (0=main), has EXIF, assigned to group, has SN,
optional expected quantity, placed serial count, draft serial count].
Favor matching rows with verified shortages. Draft counts are not placements. Missing last
three fields means unknown, not zero. Photo order without EXIF is uncertain.
Return only JSON {"photos":[...]} with listed photo numbers, or {"photos":[]}.
"""

CASE_FORMAT = """
Each case is [photo, equipment, currentRow, previousEXIFRow, nextEXIFRow, hasSN, hasREF, hasLOT,
duplicateSerialAcrossRows, unsupportedCode, secondRead, options, totalExactRows].
Row 1 is the main unit; 2 onwards are accessories. Row 0 means unplaced or unknown.
secondRead: 0 unavailable, 1 corroborates, 2 contradicts, 3 no comparable fields.
Each option is [row, exactModel, exactREF, documentedSN, nameSimilarityPercent,
expectedQuantity, placedSerialCount, secondReadProductMatch]. Flags are 1=yes and 0=no.
Return only JSON {"decisions":[[photo,targetRow],...]} in priority order for up to five distinct
photos. Use 0 for inspection without reassignment. Never supply a row outside that photo's options.
Return {"decisions":[]} if there are no useful interventions.
Cases:
"""


def load_policy():
    policy = SKILL.read_text(encoding="utf-8").partition("## Independent review policy")[2].strip()
    if not policy or len(policy) > 8000:
        raise ValueError("Invalid ATICert review policy")
    return policy


def review_prompt(batch, policy=None):
    """Reject arbitrary server text. Only the local skill and bounded numbers enter the CLI."""
    if not isinstance(batch, list) or not 1 <= len(batch) <= 12:
        raise ValueError
    allowed = {}
    for case in batch:
        if not isinstance(case, list) or len(case) != 13 or not isinstance(case[11], list) or not 1 <= len(case[11]) <= 5:
            raise ValueError
        if not all(type(v) is int and 0 <= v <= 10**9 for v in case[:11] + case[12:]):
            raise ValueError
        if not case[0] or not case[1] or case[0] in allowed or max(case[5:10]) > 1 or case[10] > 3:
            raise ValueError
        options = {0}
        for row in case[11]:
            if not isinstance(row, list) or len(row) != 8 or not all(
                    (type(v) is int or (i == 5 and type(v) is float)) and 0 <= v <= 10**9
                    for i, v in enumerate(row)):
                raise ValueError
            if row[0] in options or max(*row[1:4], row[7]) > 1 or row[4] > 100:
                raise ValueError
            options.add(row[0])
        allowed[case[0]] = options
    return (policy or load_policy()) + CASE_FORMAT + json.dumps(batch, allow_nan=False), allowed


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
        if c["eligible"] is not True or (c["has_sn"] is not True and c.get("has_metadata") is not True):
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
                       int(c["machine"] is not None), int(c["has_sn"] is True), *counts.get(label, [])])
    return result


async def stop(process):
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
    await process.wait()


async def cli(argv, timeout, stderr=DEVNULL, *, cwd=ROOT, prompt=None):
    if sys.platform == "win32":
        # Resolve npm-provided CLI shims with PATHEXT before entering the temporary directory.
        executable = shutil.which(argv[0])
        if not executable:
            raise FileNotFoundError(argv[0])
        argv = (executable, *argv[1:])
    process = await asyncio.create_subprocess_exec(
        *argv, cwd=cwd, stdin=PIPE if prompt is not None else DEVNULL, stdout=PIPE, stderr=stderr)
    try:
        out, _ = await asyncio.wait_for(process.communicate(prompt.encode() if prompt is not None else None), timeout)
        if process.returncode:
            raise OSError
        return out.decode()
    finally:
        await stop(process)


async def logged_in(provider="cursor"):
    try:
        # Inherit the detached process's stable directory, not the evictable npx package.
        if provider == "claude":
            status = json.loads(await cli(("claude", "auth", "status", "--json"), 15, cwd=None))
            return isinstance(status, dict) and status.get("loggedIn") is True
        if provider == "codex":
            status = await cli(("codex", "login", "status"), 8, STDOUT, cwd=None)
            return bool(re.search(r"(?im)^Logged in (?:using|with) \S", status))
        if provider != "cursor":
            return False
        status = await cli(("agent", "status"), 8, STDOUT)
        status = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", status)
        return bool(re.search(r"(?im)^[^\w\n]*(?:logged in|authenticated) (?:as|via|with) \S", status))
    except (OSError, asyncio.TimeoutError, ValueError):
        return False


async def ask_reviewer(prompt, provider):
    if provider == "cursor":
        text = await cli((*AGENT, prompt), 120)
    else:
        # Only send the policy and numeric evidence. No project files or chat history.
        argv = {"codex": CODEX, "claude": CLAUDE}[provider]
        with tempfile.TemporaryDirectory(prefix="aticert-review-") as folder:
            text = await cli(argv, 120, cwd=folder, prompt=prompt)
        if provider == "codex":
            return json.loads(text)
    reply = json.loads(text)
    if reply["type"] != "result" or reply["subtype"] != "success" or reply["is_error"] is not False:
        raise ValueError("Review failed")
    return json.loads(reply["result"])


async def review(evidence, provider="cursor", *, policy=None):
    try:
        if "cases" in evidence:
            prompt, allowed = review_prompt(evidence["cases"], policy)
        else:
            data = rows(evidence)
            if not data:
                return []
            allowed = {row[0] for row in data}
            prompt = PROMPT + json.dumps(data)
        result = await ask_reviewer(prompt, provider)
        if "cases" in evidence:
            votes = result["decisions"]
            if list(result) != ["decisions"] or not isinstance(votes, list) or len(votes) > 5:
                return None
            for vote in votes:
                if (not isinstance(vote, list) or len(vote) != 2 or not all(type(n) is int for n in vote)
                        or vote[1] not in allowed.pop(vote[0], ())):
                    return None
            return {"decisions": votes}
        photos = result["photos"]
        if (list(result) == ["photos"] and isinstance(photos, list) and len(photos) <= 5
                and all(type(p) is int and p in allowed for p in photos)
                and len(set(photos)) == len(photos)):
            return photos
    except (OSError, asyncio.TimeoutError, KeyError, TypeError, ValueError, RecursionError):
        pass
    return None


def checked_job(reply, message):
    job = reply["job"]
    if job is not None:
        if (message["state"] != "ready" or not isinstance(job["id"], str)
                or not 1 <= len(job["id"]) <= 128 or not isinstance(job["evidence"], dict)):
            raise ValueError
    return job


async def exchange(ssh, message):
    ssh.stdin.write(json.dumps(message).encode() + b"\n")
    await ssh.stdin.drain()
    line = await ssh.stdout.readline()
    if not line.endswith(b"\n"):
        raise ConnectionError
    return checked_job(json.loads(line), message)


async def main(provider="cursor"):
    transport = bridge("worker")
    ssh = task = completed = None
    available = False
    check_at = 0
    previous, heartbeat = "", "--:--:--"
    labels = {"ready": "Ready", "busy": "Reviewing", "error": "CLI or login error"}
    print(f"ATICert · {PROVIDERS[provider][0]} · Press Ctrl-C to stop")
    try:
        while True:
            if task and task.done():
                photos = task.result()
                completed = {"id": job_id, **(photos if isinstance(photos, dict) else {"photos": photos})}
                task = None
                if photos is None:
                    available, check_at = False, time.monotonic() + 60
            if not task and time.monotonic() >= check_at:
                available = await logged_in(provider)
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
                    task = asyncio.create_task(review(job["evidence"], provider))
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


async def control(command, provider="cursor"):
    if command == "run":
        await main(provider)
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
        if not await logged_in(provider):
            raise ValueError(f"Install {PROVIDERS[provider][0]} and sign in with `{PROVIDERS[provider][1]}`.")
        print("CLI is signed in.")
    reply = json.loads(await cli(bridge("status"), 20))
    state = reply["state"]
    if state not in ("ready", "busy", "offline", "error"):
        raise ValueError("Invalid status response.")
    if command == "doctor":
        print("Connected to the server over SSH.")
    print(json.dumps({"state": state, "age_s": reply.get("age_s")}))
    return state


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
