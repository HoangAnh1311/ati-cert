#!/usr/bin/env bash
# Cold start (after a reboot or crash), idempotent: vision model, the active app color, the front proxy, the public
# tunnel. Running parts are left alone, so this never interrupts the site; to roll out new code use scripts/deploy.sh.
. "$(dirname "$0")/lib.sh"
cd "$ROOT"
# Vietnamese file names (template, uploads) need UTF-8 even when the server locale is latin-1
# (tmux sessions inherit the tmux server's environment, so it is set inside each command)
UTF8="export LANG=C.UTF-8 LC_ALL=C.UTF-8 PYTHONUTF8=1;"

VLLM_BIN="${VLLM_BIN:-$HOME/codes/kltn/.venv-vllm/bin/vllm}"
VL_MODEL="${VL_MODEL:-Qwen/Qwen3-VL-30B-A3B-Instruct-FP8}"

if [ "${GSKT_START_VLLM:-1}" = 1 ] && ! tmux has-session -t gskt-vl 2>/dev/null; then
  tmux new-session -d -s gskt-vl "$UTF8 HF_HUB_OFFLINE=1 VLLM_USE_DEEP_GEMM=0 $VLLM_BIN serve $VL_MODEL \
    --host 127.0.0.1 --port 8811 --served-model-name gskt-vl \
    --gpu-memory-utilization 0.50 --max-model-len 65536 --max-num-seqs 8 \
    --limit-mm-per-prompt '{\"image\":1}' 2>&1 | tee -a logs/vllm.log"
fi

if ! pid_of proxy >/dev/null && [ "$(curl -s -o /dev/null -w '%{http_code}' -m 3 "http://127.0.0.1:$PUBLIC_PORT/api/health" || true)" != 000 ]; then
  die ":$PUBLIC_PORT is served by something other than the front proxy (the pre-proxy single uvicorn?) – see scripts/cutover.sh"
fi

COLOR="blue" RELEASE=""
if [ -f "$RUN_DIR/upstream.json" ]; then
  state="$(cat "$RUN_DIR/upstream.json")"
  COLOR="$(json_get "$state" color)"
  RELEASE="$(json_get "$state" release)"
fi
PORT="$(port_of "$COLOR")"
if p="$(pid_of "$COLOR")"; then
  say "$COLOR already running (pid $p)"
else
  if [ -z "$RELEASE" ] || [ ! -d "$RELEASES/$RELEASE" ]; then
    RELEASE="$(basename "$(make_release)")"
    say "release $RELEASE created from the working tree"
  fi
  say "starting $COLOR :$PORT release $RELEASE"
  start_color "$COLOR" "$RELEASES/$RELEASE"
  wait_healthy "$PORT" "$RELEASE" "$COLOR" || { tail -n 30 "$LOGS/web-$COLOR.log"; die "$COLOR did not become healthy"; }
  [ -f "$RUN_DIR/history" ] || echo "$(date +%s) $RELEASE $COLOR" >"$RUN_DIR/history"
fi
if [ ! -f "$RUN_DIR/upstream.json" ]; then
  printf '{"port": %s, "color": "%s", "release": "%s", "at": %s}\n' "$PORT" "$COLOR" "$RELEASE" "$(date +%s)" >"$RUN_DIR/upstream.json"
fi

if p="$(pid_of proxy)"; then
  say "proxy already running (pid $p)"
else
  say "starting proxy :$PUBLIC_PORT -> $COLOR :$PORT"
  start_proxy 30
  for _ in $(seq 1 100); do ctl status >/dev/null 2>&1 && break; sleep 0.2; done
  ctl status >/dev/null 2>&1 || { tail -n 30 "$LOGS/proxy.log"; die "proxy did not start"; }
fi

if [ "${GSKT_START_TUNNEL:-1}" = 1 ]; then
  if ! tmux has-session -t gskt-tunnel 2>/dev/null; then
    tmux new-session -d -s gskt-tunnel "cloudflared tunnel --no-autoupdate --url http://127.0.0.1:$PUBLIC_PORT 2>&1 | tee logs/tunnel.log"
  fi
  for _ in $(seq 1 30); do
    url=$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' logs/tunnel.log 2>/dev/null | tail -1 || true)
    [ -n "$url" ] && break
    sleep 1
  done
  echo "Public URL: ${url:-(not available yet; see logs/tunnel.log)}"
fi
h="$(health "$PUBLIC_PORT")"
say "up: :$PUBLIC_PORT -> $COLOR, ui $(json_get "$h" ui), role $(json_get "$h" role)"
