#!/usr/bin/env bash
# Mac-side controls. Never pass a URL, token or any certificate text to a shell on the server.
set -euo pipefail
cd "$(dirname "$0")/.."
name=gskt-astra
python="$PWD/.venv/bin/python"
[[ -x "$python" ]] || python=$(command -v python3)
case "${1:-status}" in
  start)
    # macOS screen -ls can return 1 even when it lists an attached or detached screen.
    sessions=$(screen -ls 2>&1 || true)
    if [[ ! $sessions =~ [0-9]+\.gskt-astra[[:space:]] ]]; then
      screen -dmS "$name" "$python" -Bu "$PWD/apps/agent/worker.py" run
    fi
    ;;
  follow) exec screen -r "$name" ;;
  status|doctor|run|pair) exec "$python" -Bu apps/agent/worker.py "${1:-status}" ;;
  *) echo "Usage: bash scripts/astra.sh start|follow|run|status|doctor|pair" >&2; exit 2 ;;
esac
