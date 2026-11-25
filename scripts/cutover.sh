#!/usr/bin/env bash
# One-time move from the single uvicorn on :$PUBLIC_PORT (old start.sh, tmux gskt-web) to front proxy + blue/green.
# The new blue starts on its own port while the old server keeps serving; the proxy is started waiting for the public
# port; the old server gets SIGTERM, which closes its listening socket at once (the proxy binds it within ~1 ms) and
# then lets its open requests finish. The tunnel is not touched (it keeps pointing at :$PUBLIC_PORT).
# The worker lease is pre-assigned to the old server's pid, so blue starts the image queue only after the old one exited.
#
#   scripts/cutover.sh [--force]   (refuses unless the old server reports queue 0 and imports 0)
#   scripts/cutover.sh --undo [--force]   back to one app server on :$PUBLIC_PORT in tmux gskt-web, code from
#                                         $GSKT_LEGACY_DIR (default: this tree); same ~1 ms handover, same idle check
. "$(dirname "$0")/lib.sh"
cd "$ROOT"
LEGACY_SESSION="${GSKT_LEGACY_SESSION:-gskt-web}"
LEGACY_DIR="${GSKT_LEGACY_DIR:-$ROOT}"

legacy_pid() {
  pgrep -u "$(id -u)" -f "python.* ([^ ]*uvicorn app.main:app --host 127.0.0.1|[^ ]*gskt_proxy.py serve-app) --port $PUBLIC_PORT( |$)" | head -n 1
}

if [ "${1:-}" = --undo ]; then
  pid_of proxy >/dev/null || die "the front proxy is not running, nothing to undo"
  H="$(health "$PUBLIC_PORT")"
  if [ "${2:-}" != --force ]; then
    [ "$(json_get "$H" queue)" = 0 ] && [ "$(json_get "$H" imports)" = 0 ] || die "busy (queue/imports not 0); retry when idle or use --force"
  fi
  mkdir -p "$LEGACY_DIR/logs"
  {
    echo '#!/usr/bin/env bash'
    printf 'cd %q\n' "$LEGACY_DIR"
    printf 'export LANG=C.UTF-8 LC_ALL=C.UTF-8 PYTHONUTF8=1 GSKT_DATA_DIR=%q\n' "$DATA_DIR"
    passthrough_env
    printf '%q %q serve-app --port %s --wait 60 2>&1 | tee -a logs/web.log\n' "$PY" "$ROOT/scripts/gskt_proxy.py" "$PUBLIC_PORT"
  } >"$RUN_DIR/legacy.sh"
  LINES=0
  [ -f "$LEGACY_DIR/logs/web.log" ] && LINES="$(wc -l <"$LEGACY_DIR/logs/web.log")"
  tmux kill-session -t "$LEGACY_SESSION" 2>/dev/null || true
  tmux new-session -d -s "$LEGACY_SESSION" "bash '$RUN_DIR/legacy.sh'"
  for _ in $(seq 1 150); do tail -n +"$((LINES + 1))" "$LEGACY_DIR/logs/web.log" 2>/dev/null | grep -q "waiting for" && break; sleep 0.1; done
  tail -n +"$((LINES + 1))" "$LEGACY_DIR/logs/web.log" 2>/dev/null | grep -q "waiting for" || die "single server is not waiting for the port; proxy untouched"
  say "undo: stopping the proxy, the single server takes :$PUBLIC_PORT"
  stop_pid "$(pid_of proxy)" 30
  [ "$RUNNER" = tmux ] && tmux kill-session -t "$PREFIX-proxy" 2>/dev/null || true
  for _ in $(seq 1 100); do [ -n "$(health "$PUBLIC_PORT" 1)" ] && break; sleep 0.05; done
  say "single server on :$PUBLIC_PORT: $(health "$PUBLIC_PORT")"
  for c in blue green; do if p="$(pid_of "$c")"; then kill -TERM "$p"; fi; done
  for c in blue green; do if p="$(pid_of "$c")"; then stop_pid "$p" 600; fi; done
  for c in blue green; do [ "$RUNNER" = tmux ] && tmux kill-session -t "$PREFIX-$c" 2>/dev/null || true; done
  rm -f "$RUN_DIR/upstream.json"
  say "undo done; colors stopped. Note: the new start.sh refuses while this server holds :$PUBLIC_PORT – redo with scripts/cutover.sh"
  exit 0
fi

pid_of proxy >/dev/null && die "the front proxy is already running – cutover was done (see scripts/status.sh)"
LEGACY="$(legacy_pid)"
[ -n "$LEGACY" ] || die "no single uvicorn found on :$PUBLIC_PORT"
H="$(health "$PUBLIC_PORT")"
[ -n "$H" ] || die "old server pid $LEGACY does not answer /api/health"
say "old server pid $LEGACY: $H"
if [ "${1:-}" != --force ]; then
  [ "$(json_get "$H" queue)" = 0 ] && [ "$(json_get "$H" imports)" = 0 ] || die "old server is busy (queue/imports not 0); retry when idle or use --force"
fi

# the old server knows no lease: hold it in its name until its pid is gone
"$PY" - "$DATA_DIR/gskt.db" "$LEGACY" <<'EOF'
import socket, sqlite3, sys, time
db = sqlite3.connect(sys.argv[1], timeout=10)
db.execute("CREATE TABLE IF NOT EXISTS leases (name TEXT PRIMARY KEY, owner TEXT NOT NULL, expires REAL NOT NULL)")
db.execute("INSERT OR REPLACE INTO leases(name, owner, expires) VALUES('worker', ?, ?)", (f"{socket.gethostname()}:{sys.argv[2]}:legacy", time.time() + 86400))
db.commit()
EOF

RELEASE="$(make_release)" REL_ID="$(basename "$RELEASE")"
say "release $REL_ID; starting blue :$BLUE_PORT next to the old server"
start_color blue "$RELEASE"
wait_healthy "$BLUE_PORT" "$REL_ID" blue || { tail -n 30 "$LOGS/web-blue.log"; p="$(pid_of blue || true)"; [ -n "$p" ] && stop_pid "$p" 30; die "blue did not start; old server untouched"; }
smoke "$BLUE_PORT" "$(ui_of "$RELEASE")" || { p="$(pid_of blue || true)"; [ -n "$p" ] && stop_pid "$p" 30; die "blue failed the smoke test; old server untouched"; }
say "blue healthy (role $(json_get "$(health "$BLUE_PORT")" role))"

printf '{"port": %s, "color": "blue", "release": "%s", "at": %s}\n' "$BLUE_PORT" "$REL_ID" "$(date +%s)" >"$RUN_DIR/upstream.json"
echo "$(date +%s) $REL_ID blue" >>"$RUN_DIR/history"
LINES=0
[ -f "$LOGS/proxy.log" ] && LINES="$(wc -l <"$LOGS/proxy.log")"
start_proxy 60
waiting() { tail -n +"$((LINES + 1))" "$LOGS/proxy.log" 2>/dev/null | grep -q "waiting for"; }
for _ in $(seq 1 150); do waiting && break; sleep 0.1; done
if ! waiting; then
  p="$(pid_of proxy || true)"; [ -n "$p" ] && kill -TERM "$p"
  die "proxy is not waiting for the port (see $LOGS/proxy.log); old server untouched"
fi

# probe: new connections every 5 ms during the switch; reports refused/failed requests and the longest gap
"$PY" - "$PUBLIC_PORT" >"$RUN_DIR/cutover-probe.json" <<'EOF' &
import http.client, json, sys, time
port, fails, gap, last_ok, end = int(sys.argv[1]), 0, 0.0, time.time(), time.time() + 6
n = 0
while time.time() < end:
    n += 1
    try:
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request("GET", "/api/me")
        ok = c.getresponse().status == 200
        c.close()
    except OSError:
        ok = False
    now = time.time()
    if ok:
        gap, last_ok = max(gap, now - last_ok), now
    else:
        fails += 1
    time.sleep(0.005)
print(json.dumps({"requests": n, "failed": fails, "max_gap_ms": round(gap * 1000)}))
EOF
PROBE=$!
sleep 1
say "SIGTERM old server pid $LEGACY"
kill -TERM "$LEGACY"
until ctl status >/dev/null 2>&1; do sleep 0.01; done
via="$(curl -s -D - -o /dev/null -m 5 "http://127.0.0.1:$PUBLIC_PORT/api/health" | tr -d '\r' | awk -F': ' 'tolower($1)=="x-gskt-upstream"{print $2}')"
wait "$PROBE" || true
say "proxy serving :$PUBLIC_PORT, answered by: ${via:-NOTHING}; switch probe: $(cat "$RUN_DIR/cutover-probe.json")"
for _ in $(seq 1 600); do kill -0 "$LEGACY" 2>/dev/null || break; sleep 0.1; done
kill -0 "$LEGACY" 2>/dev/null && say "WARNING: old server still finishing requests (pid $LEGACY)" || say "old server exited"
tmux kill-session -t "$LEGACY_SESSION" 2>/dev/null || true
for _ in $(seq 1 50); do [ "$(json_get "$(health "$BLUE_PORT")" role)" = worker ] && break; sleep 0.2; done
say "blue role: $(json_get "$(health "$BLUE_PORT")" role)"
"$ROOT/scripts/status.sh"
