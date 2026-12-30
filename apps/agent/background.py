"""Detached ATICert reviewer. Only the child owns the lifetime lock and heartbeat."""
import asyncio
import errno
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_BOOT = ("import sys; sys.path.append(sys.argv[1]); "
         "from apps.agent.background import _daemon; _daemon()")
_STATES = ("ready", "busy", "error", "disconnected")
_ORIGIN = re.compile(r"https://[A-Za-z0-9.:\[\]-]+/?")
_HEARTBEAT = "reviewer.json"
_START_TIMEOUT = 10


def _directory():
    folder = Path.home().resolve() / ".aticert"
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink() or folder.resolve() != folder:
        raise ValueError("Refusing a linked ATICert directory.")
    if os.name == "posix":
        info = folder.stat()
        if info.st_uid != os.getuid():
            raise ValueError("The ATICert directory belongs to another user.")
        if info.st_mode & 0o077:
            folder.chmod(0o700)
    return folder


@contextmanager
def _lock(folder):
    # Never unlink this file: contenders must all lock the same inode. Closing
    # the descriptor (including on a crash) releases the kernel lock.
    with (folder / "reviewer.lock").open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            yield False
        else:
            yield True


def _read(folder):
    try:
        with (folder / _HEARTBEAT).open(encoding="utf-8") as stream:
            record = json.load(stream)
            age = max(0, int(time.time() - os.fstat(stream.fileno()).st_mtime))
        if (record["state"] in _STATES and record["provider"] in ("codex", "claude")
                and _ORIGIN.fullmatch(record["origin"])
                and re.fullmatch(r"[0-9a-f]{32}", record["instance"])):
            return record["instance"], dict(state=record["state"], provider=record["provider"],
                                            origin=record["origin"], age_s=age)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        pass
    return None, None


def _current(folder):
    if (folder / _HEARTBEAT).exists():
        with _lock(folder) as free:
            if not free:
                return _read(folder)
    return None, None


def status():
    """Return public fields only. A heartbeat left by a crashed child is offline."""
    _, info = _current(_directory())
    return info or dict(state="offline", provider=None, origin=None, age_s=None)


def stop():
    """Request shutdown of this instance only, even if another starts meanwhile."""
    folder = _directory()
    instance, _ = _current(folder)
    if instance:
        (folder / (instance + ".stop")).touch()
    return bool(instance)


def _daemon():
    origin, provider, token, instance = json.loads(sys.stdin.buffer.read())
    with open(os.devnull, "rb") as null:
        os.dup2(null.fileno(), sys.stdin.fileno())
    folder = Path.cwd()
    with _lock(folder) as owned:
        if not owned:
            sys.exit(2)
        heartbeat = folder / _HEARTBEAT
        pending = folder / "reviewer.tmp"
        marker = folder / (instance + ".stop")

        def report(state):
            if state not in _STATES:
                raise ValueError("Invalid reviewer state.")
            record = dict(instance=instance, state=state, provider=provider, origin=origin)
            pending.write_text(json.dumps(record), encoding="utf-8")
            # Windows readers can briefly prevent replacement.
            for attempt in range(5):
                try:
                    pending.replace(heartbeat)
                    return
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.02)

        def stopped():
            # The first poll follows policy loading but precedes the first
            # network request. Acknowledge startup without claiming connectivity.
            if not heartbeat.exists():
                report("disconnected")
            return marker.exists()

        try:
            heartbeat.unlink(missing_ok=True)
            pending.unlink(missing_ok=True)
            from . import device
            asyncio.run(device.serve(origin, provider, token, stopped, report))
        finally:
            heartbeat.unlink(missing_ok=True)
            pending.unlink(missing_ok=True)
            marker.unlink(missing_ok=True)


def start(origin, provider, token):
    """Wait for our own child's acknowledgement, never another launcher's."""
    if not isinstance(origin, str) or not _ORIGIN.fullmatch(origin):
        raise ValueError("Expected the ATICert HTTPS origin.")
    if provider not in ("codex", "claude") or not isinstance(token, str) or not token:
        raise ValueError("Invalid reviewer or missing pairing token.")
    instance = secrets.token_hex(16)
    options = (dict(creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
               if os.name == "nt" else dict(start_new_session=True))
    try:
        folder = _directory()
        child = subprocess.Popen(
            [sys.executable, "-I", "-S", "-B", "-c", _BOOT, str(_ROOT)], cwd=folder,
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options)
        try:
            with child.stdin:
                child.stdin.write(json.dumps([origin, provider, token, instance]).encode("ascii"))
            deadline = time.monotonic() + _START_TIMEOUT
            while child.poll() is None:
                if _read(folder)[0] == instance:
                    # Reap the child if the calling Python process stays alive.
                    threading.Thread(target=child.wait, daemon=True).start()
                    return
                if time.monotonic() >= deadline:
                    raise ValueError("Timed out starting the ATICert reviewer.")
                time.sleep(0.05)
            if child.returncode == 2:
                raise ValueError("An ATICert reviewer is already running.")
            raise ValueError("The ATICert reviewer failed to start.")
        except BaseException:
            if child.poll() is None:
                child.kill()  # Only our own unacknowledged child, never a PID from disk.
            child.wait()
            raise
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        raise ValueError("Could not start the ATICert reviewer.") from exc
