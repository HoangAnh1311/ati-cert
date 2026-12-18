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


