# Shared settings and helpers for start.sh / deploy.sh / rollback.sh / status.sh / stop.sh / cutover.sh.
#
# Layout: a permanent front proxy on $PUBLIC_PORT (cloudflared points here) forwards to the active color, "blue"
# ($BLUE_PORT) or "green" ($GREEN_PORT). Each color runs an immutable snapshot of the code ($RELEASES/<id>) against the
# shared data dir. A staging copy overrides any of these in $ROOT/deploy.local.env (never rsynced to production).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
[ -f "$ROOT/deploy.local.env" ] && . "$ROOT/deploy.local.env"

PREFIX="${GSKT_TMUX_PREFIX:-gskt}"
PUBLIC_PORT="${GSKT_PORT:-8820}"
BLUE_PORT="${GSKT_BLUE_PORT:-8821}"
GREEN_PORT="${GSKT_GREEN_PORT:-8822}"
DATA_DIR="${GSKT_DATA_DIR:-$ROOT/data}"
RUN_DIR="${GSKT_RUN_DIR:-$ROOT/run}"
RELEASES="${GSKT_RELEASES:-$ROOT/releases}"
LOGS="${GSKT_LOG_DIR:-$ROOT/logs}"
VENV="${GSKT_VENV:-$ROOT/.venv}"
KEEP_RELEASES="${GSKT_KEEP_RELEASES:-10}"
HEALTH_WAIT="${GSKT_HEALTH_WAIT:-120}"
RUNNER="${GSKT_RUNNER:-tmux}"
command -v tmux >/dev/null 2>&1 || RUNNER=bg
PY="$VENV/bin/python"
mkdir -p "$RUN_DIR" "$RELEASES" "$LOGS" "$DATA_DIR"
DATA_DIR="$(cd "$DATA_DIR" && pwd)"

say() { printf '%s [%s] %s\n' "$(date '+%H:%M:%S')" "$(basename "$0" .sh)" "$*"; }
die() { say "ERROR: $*" >&2; exit 1; }

port_of() { case "$1" in blue) echo "$BLUE_PORT" ;; green) echo "$GREEN_PORT" ;; *) die "unknown color $1" ;; esac; }
other() { [ "$1" = blue ] && echo green || echo blue; }

# json_get <json> <dotted.key>  -> value ('' when missing)
json_get() {
  "$PY" -c 'import json,sys
v=json.loads(sys.argv[1] or "{}")
for k in sys.argv[2].split("."):
    v=v.get(k) if isinstance(v,dict) else None
print("" if v is None else (str(v).lower() if isinstance(v,bool) else v))' "$1" "$2" 2>/dev/null || true
}

# pid of a running component (blue, green, proxy), checked against its command line so a reused pid does not count
pid_of() {
  local f="$RUN_DIR/$1.pid" p
  [ -f "$f" ] || return 1
  p="$(cat "$f")"
  kill -0 "$p" 2>/dev/null || return 1
  ps -o args= -p "$p" 2>/dev/null | grep -qE "uvicorn|gskt_proxy" || return 1
  echo "$p"
}

ctl() { "$PY" "$ROOT/scripts/gskt_proxy.py" ctl --run-dir "$RUN_DIR" "$@"; }
health() { curl -s -m "${2:-5}" "http://127.0.0.1:$1/api/health" 2>/dev/null || true; }

active_color() {
  local s
  s="$(ctl status 2>/dev/null || true)"
  [ -n "$(json_get "$s" active.color)" ] && { json_get "$s" active.color; return; }
  [ -f "$RUN_DIR/upstream.json" ] && json_get "$(cat "$RUN_DIR/upstream.json")" color
}

ui_of() {
  local web="$1/static"
  [ ! -d "$1/apps/web" ] || web="$1/apps/web"
  grep -o 'app\.js?v=[0-9A-Za-z]*' "$web/index.html" | head -1 | cut -d= -f2
}

# spawn <name> <script-body>: run a long-lived server in tmux session $PREFIX-<name> (or in the background without tmux)
spawn() {
  local name="$1" script="$RUN_DIR/$1.sh"
  printf '#!/usr/bin/env bash\n%s\n' "$2" >"$script"
  chmod +x "$script"
  if [ "$RUNNER" = tmux ]; then
    tmux kill-session -t "$PREFIX-$name" 2>/dev/null || true
    tmux new-session -d -s "$PREFIX-$name" "bash '$script'"
  else
    "$PY" -c 'import os, sys; os.setsid(); os.execvp("bash", ["bash", sys.argv[1]])' "$script" </dev/null >/dev/null 2>&1 &
  fi
}

passthrough_env() {
  env | grep -E '^(GSKT_|VISION_|BRAVE_|OPENFDA_|NO_PROXY=|no_proxy=)' | grep -vE '^GSKT_(DATA_DIR|RELEASE)=' | while IFS='=' read -r k v; do
    printf 'export %s=%q\n' "$k" "$v"
  done
}

# snapshot the working tree into an immutable release dir, print its path
make_release() {
  local ui id dir
  ui="$(ui_of "$ROOT")"
  id="$(date +%Y%m%d-%H%M%S)-ui${ui:-x}"
  dir="$RELEASES/$id"
  [ -e "$dir" ] && dir="$dir-$$"
  mkdir -p "$dir"
  rsync -a --exclude __pycache__ "$ROOT/apps/api/app" "$ROOT/apps/api/templates" "$dir/"
  rsync -a "$ROOT/apps/web/" "$dir/static/"
  cp -p "$ROOT/apps/api/requirements.txt" "$dir/"
  [ -f "$ROOT/.env" ] && cp -p "$ROOT/.env" "$dir/"
  echo "$dir"
}

# start_color <color> <release-dir>
start_color() {
  local color="$1" release="$2" port
  port="$(port_of "$color")"
  rm -f "$RUN_DIR/$color.pid"
  spawn "$color" "export LANG=C.UTF-8 LC_ALL=C.UTF-8 PYTHONUTF8=1
$(passthrough_env)
export GSKT_DATA_DIR='$DATA_DIR' GSKT_RELEASE='$(basename "$release")'
cd '$release'
echo \$\$ > '$RUN_DIR/$color.pid'
echo \"== \$(date '+%F %T') start $color :$port release \$GSKT_RELEASE\" >> '$LOGS/web-$color.log'
exec '$VENV/bin/uvicorn' app.main:app --host 127.0.0.1 --port $port --proxy-headers \\
  --timeout-keep-alive 75 --timeout-graceful-shutdown 900 >> '$LOGS/web-$color.log' 2>&1"
}

start_proxy() {
  spawn proxy "export LANG=C.UTF-8 LC_ALL=C.UTF-8 PYTHONUTF8=1
exec '$PY' '$ROOT/scripts/gskt_proxy.py' serve --port $PUBLIC_PORT --run-dir '$RUN_DIR' --wait ${1:-60} >> '$LOGS/proxy.log' 2>&1"
}

# wait_healthy <port> <release-id> [<color>] -> 0 when /api/health answers for that release within HEALTH_WAIT s;
# gives up early once the color's process has exited
wait_healthy() {
  local port="$1" release="$2" color="${3:-}" h start=$SECONDS end=$((SECONDS + HEALTH_WAIT))
  while [ $SECONDS -lt $end ]; do
    h="$(health "$port" 3)"
    if [ -n "$h" ] && [ "$(json_get "$h" release)" = "$release" ]; then return 0; fi
    if [ -n "$color" ] && [ $((SECONDS - start)) -ge 3 ] && ! pid_of "$color" >/dev/null; then
      say "$color exited during startup"
      return 1
    fi
    sleep 0.5
  done
  return 1
}

# smoke <port> <ui>: read-only checks of what a browser and the SPA need first
smoke() {
  local port="$1" ui="$2" base="http://127.0.0.1:$1" code
  curl -sf -m 10 "$base/" | grep -q "app.js?v=$ui" || { say "smoke: / does not reference app.js?v=$ui"; return 1; }
  for path in "/static/app.js?v=$ui" /static/styles.css /api/me /api/catalog /api/certs /api/stats/labels; do
    code="$(curl -s -o /dev/null -w '%{http_code}' -m 20 "$base$path")"
    [ "$code" = 200 ] || { say "smoke: GET $path -> $code"; return 1; }
  done
  [ "$(json_get "$(health "$port")" ui)" = "$ui" ] || { say "smoke: health ui != $ui"; return 1; }
}

# stop_pid <pid> <timeout-s>: SIGTERM, wait, SIGKILL as a last resort
stop_pid() {
  local pid="$1" end=$((SECONDS + $2))
  kill -TERM "$pid" 2>/dev/null || return 0
  while kill -0 "$pid" 2>/dev/null && [ $SECONDS -lt $end ]; do sleep 0.2; done
  if kill -0 "$pid" 2>/dev/null; then say "pid $pid still running after $2 s, killing"; kill -KILL "$pid" 2>/dev/null || true; fi
}

lease_owner() {
  "$PY" - "$DATA_DIR/gskt.db" <<'EOF' 2>/dev/null || true
import sqlite3, sys, time
try:
    row = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True).execute("SELECT owner, expires FROM leases WHERE name='worker'").fetchone()
except sqlite3.Error:
    row = None
print(f"{row[0]} (expires in {row[1] - time.time():.0f} s)" if row else "-")
EOF
}

prune_releases() {
  local keep=" " r
  for c in blue green; do
    [ -f "$RUN_DIR/$c.sh" ] && keep+="$(grep -o "GSKT_RELEASE='[^']*'" "$RUN_DIR/$c.sh" | cut -d"'" -f2) "
  done
  [ -f "$RUN_DIR/history" ] && keep+="$(tail -n 3 "$RUN_DIR/history" | awk '{print $2}' | tr '\n' ' ')"
  ls -1 "$RELEASES" | sort -r | tail -n +$((KEEP_RELEASES + 1)) | while read -r r; do
    case "$keep" in *" $r "*) ;; *) rm -rf "${RELEASES:?}/$r" ;; esac
  done
}
