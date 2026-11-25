#!/usr/bin/env bash
# Stop the proxy and both colors (graceful: running analyses finish first). This takes the site DOWN – for staging,
# tests and maintenance only; deploys never need it. vLLM and the tunnel are not touched.
#   scripts/stop.sh --yes
. "$(dirname "$0")/lib.sh"
[ "${1:-}" = --yes ] || die "this takes the site down; run with --yes"
for c in blue green; do
  if p="$(pid_of "$c")"; then say "stopping $c (pid $p)"; kill -TERM "$p"; fi
done
for c in blue green; do
  if p="$(pid_of "$c")"; then stop_pid "$p" $(( ${GSKT_DRAIN_VISION_S:-240} + ${GSKT_DRAIN_IMPORT_S:-300} + 30 )); fi
done
if p="$(pid_of proxy)"; then say "stopping proxy (pid $p)"; stop_pid "$p" 30; fi
if [ "$RUNNER" = tmux ]; then
  for n in proxy blue green; do tmux kill-session -t "$PREFIX-$n" 2>/dev/null || true; done
fi
say "stopped"
