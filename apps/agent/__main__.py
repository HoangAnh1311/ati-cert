"""Install and run the optional ATICert reviewer."""
import argparse
import asyncio
import hashlib
import json
import sys
from pathlib import Path

from . import worker


CLIENTS = {"codex": (".agents", "$aticert-review"), "claude": (".claude", "/aticert-review")}
CODEX_POLICY = "policy:\n  allow_implicit_invocation: false\n"
NPX = "npx -y github:HoangAnh1311/ati-cert"


def generated(body):
    digest = hashlib.sha256(body.encode()).hexdigest()
    return body + f"\n<!-- ATICert installer: {digest} -->\n"


def needs_update(path, text, root):
    current = path
    while current != root:
        if current.is_symlink() or current.parent == current:
            raise ValueError(f"Refusing to install through a link: {path}")
        current = current.parent
    if root not in path.resolve().parents:
        raise ValueError(f"Target outside installation directory: {path}")
    if not path.exists():
        return True
    old = path.read_text(encoding="utf-8")
    if old == text:
        return False
    if path.name != "SKILL.md" or old != generated(old.rpartition("\n<!-- ATICert installer: ")[0]):
        raise ValueError(f"Local skill already exists or was modified: {path}. Back it up before installing.")
    return True


def install(provider=None, *, user=False):
    """Install in the checkout or the user's skill directories, preserving local edits."""
    root = Path.home().resolve() if user else worker.ROOT
    source = worker.SKILL.read_text(encoding="utf-8")
    if "## Independent review policy" not in source:
        raise ValueError("Missing ATICert review policy.")
    targets = {}
    names = [provider] if provider else CLIENTS
    for name in names:
        folder, _ = CLIENTS[name]
        path = root / folder / "skills" / "aticert-review"
        body = source.replace("apps.agent doctor cursor", f"apps.agent doctor {name}")
        body = body.replace("apps.agent run cursor", f"apps.agent run {name}")
        if user:
            body = body.replace("From the project root,", "From any directory,")
            body = body.replace(" On Windows use `py -3` instead of `python3`.", "")
            body = body.replace("Follow the README for", "Use").replace("python3 -m apps.agent", NPX)
        if name == "codex":
            body = body.replace("disable-model-invocation: true\n", "")
            targets[path / "agents" / "openai.yaml"] = CODEX_POLICY
        targets[path / "SKILL.md"] = generated(body)
    updates = [path for path, text in targets.items() if needs_update(path, text, root)]
    for path in updates:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(targets[path], encoding="utf-8")
    for name in names:
        print(f"{worker.PROVIDERS[name][0]}: {CLIENTS[name][1]}")
    print("Open a new session to check the reviewer." if user else
          "Open a new session in this folder to check the reviewer.")


async def launch(provider):
    state = await worker.control("doctor", provider)
    if state != "offline":
        print(f"An ATICert reviewer is already registered ({state}). No second worker started.")
        return
    await worker.control("run", provider)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python3 -m apps.agent", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("install", help="Install project skills for Codex and Claude Code")
    setup.add_argument("provider", nargs="?", choices=CLIENTS, help="Install only this skill")
    setup.add_argument("--user", action="store_true", help="Install for this user across projects")
    setup.add_argument("--run", action="store_true", help="Also start the selected reviewer if offline")
    for action in ("run", "doctor"):
        commands.add_parser(action).add_argument("provider", choices=worker.PROVIDERS)
    commands.add_parser("status")
    commands.add_parser("pair")
    args = parser.parse_args(argv)
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    if args.command == "install":
        if args.run and not args.provider:
            parser.error("Choose one reviewer: install codex --run or install claude --run.")
        try:
            install(args.provider, user=args.user)
        except (OSError, ValueError) as exc:
            sys.exit(f"Installation failed: {exc}")
        if not args.run:
            return
    try:
        if args.command in ("install", "run"):
            asyncio.run(launch(args.provider))
        else:
            asyncio.run(worker.control(args.command, getattr(args, "provider", "cursor")))
    except KeyboardInterrupt:
        print("\nStopped.")
    except (OSError, asyncio.TimeoutError, KeyError, TypeError, json.JSONDecodeError):
        sys.exit("Server connection failed. Check OpenSSH, GSKT_SSH_HOST and GSKT_REMOTE_DIR.")
    except ValueError as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
