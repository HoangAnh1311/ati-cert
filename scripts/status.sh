#!/usr/bin/env bash
# Show the front proxy, both colors, the worker lease and the public URL.
. "$(dirname "$0")/lib.sh"

s="$(ctl status 2>/dev/null || true)"
if [ -n "$(json_get "$s" active.color)" ]; then
  echo "proxy  :$PUBLIC_PORT pid $(json_get "$s" pid) -> $(json_get "$s" active.color) :$(json_get "$s" active.port) release $(json_get "$s" active.release)"
  echo "       requests $(json_get "$s" requests), errors $(json_get "$s" errors), retried $(json_get "$s" retried), in flight $(json_get "$s" inflight)"
else
  echo "proxy  :$PUBLIC_PORT NOT RUNNING ($s)"
fi
for c in blue green; do
  port="$(port_of "$c")"
  if p="$(pid_of "$c")"; then
    h="$(health "$port")"
    printf '%-6s :%s pid %s release %s ui %s role %s queue %s imports %s vision %s\n' "$c" "$port" "$p" "$(json_get "$h" release)" \
      "$(json_get "$h" ui)" "$(json_get "$h" role)" "$(json_get "$h" queue)" "$(json_get "$h" imports)" "$(json_get "$h" vision)"
  else
    printf '%-6s :%s stopped\n' "$c" "$port"
  fi
done
echo "lease  $(lease_owner)"
[ -f "$RUN_DIR/history" ] && echo "last deploys:" && tail -n 5 "$RUN_DIR/history" | while read -r t r c; do echo "  $(date -d "@$t" '+%F %T' 2>/dev/null || date -r "$t" '+%F %T') $c $r"; done
url="$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' "$LOGS/tunnel.log" 2>/dev/null | tail -1 || true)"
[ -n "$url" ] && echo "public $url"
exit 0
