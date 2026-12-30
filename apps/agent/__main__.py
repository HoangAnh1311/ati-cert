"""Install and run the optional ATICert reviewer."""
import argparse
import asyncio
import hashlib
import json
import sys
from pathlib import Path

from . import device, worker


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
        command = NPX if user else "python3 -m apps.agent"
        location = "From any directory" if user else "From the project root (on Windows replace python3 with py -3)"
        header, _, _ = source.partition("# ATICert reviewer")
        _, marker, policy = source.partition("The paired browser requests checks automatically:")
        if not marker:
            raise ValueError("Missing ATICert browser instructions.")
        body = header + f"""# ATICert reviewer

{location}, run `{command} status`.
Report one line with the local provider, state and heartbeat age when available.
Never print private pairing links, browser data or credentials.

Only on explicit setup requests, use `{command} doctor {name}` to check login and
`{command} run {name}` to open ATICert. Ask the user to compare the terminal and browser
codes before approving. Do not start another reviewer while one is running.
Use `{command} stop` only when the user asks to disconnect.

""" + marker + policy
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


async def launch(provider, url=None):
    if provider != "cursor":
        await device.connect(provider, url)
        return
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
    setup.add_argument("--run", action="store_true", help="Pair and start a background reviewer")
    run = commands.add_parser("run")
    run.add_argument("provider", choices=worker.PROVIDERS)
    for command in (setup, run):
        command.add_argument("--url", help="ATICert HTTPS address (or set ATICERT_URL)")
    commands.add_parser("doctor").add_argument("provider", choices=worker.PROVIDERS)
    commands.add_parser("status", help="Show the local background reviewer's heartbeat")
    commands.add_parser("stop", help="Stop the local reviewer and disconnect the browser")
    commands.add_parser("ssh-status", help="Check the legacy shared SSH reviewer")
    commands.add_parser("pair", help="Generate a link for the legacy SSH reviewer only")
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
        if args.command in ("status", "stop"):
            from . import background
            if args.command == "stop":
                background.stop()
                print("Local reviewer stop requested.")
            else:
                print(json.dumps(background.status()))
        elif args.command in ("install", "run"):
            asyncio.run(launch(args.provider, args.url))
        elif args.command == "doctor" and args.provider in CLIENTS:
            asyncio.run(device.check_login(args.provider))
            print("CLI is signed in.")
        else:
            command = "status" if args.command == "ssh-status" else args.command
            asyncio.run(worker.control(command, "cursor"))
    except KeyboardInterrupt:
        print("\nStopped.")
    except (OSError, asyncio.TimeoutError, KeyError, TypeError, json.JSONDecodeError):
        sys.exit("Could not contact the reviewer. Check your connection and configuration.")
    except ValueError as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
