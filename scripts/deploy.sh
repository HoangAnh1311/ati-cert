#!/usr/bin/env bash
# Zero-downtime deploy of the code in this tree (after rsync): snapshot it as a release, start it on the idle color,
# health + smoke test it there, switch the front proxy to it, then drain the old color (it finishes its requests and
# analyses, hands the image queue over through the worker lease, finishes or hands over its imports, exits).
# Any failure before the switch leaves the old color serving untouched.
#
#   scripts/deploy.sh [--skip-tests] [--release <dir>] [--no-wait]
#     --skip-tests  do not run scripts/predeploy_tests.sh
#     --release     deploy an existing release dir instead of a new snapshot (rollback.sh uses this)
#     --no-wait     return once the queue is handed over, leave the old color finishing its imports
. "$(dirname "$0")/lib.sh"

SKIP_TESTS=0 RELEASE="" WAIT=1
while [ $# -gt 0 ]; do
  case "$1" in
    --skip-tests) SKIP_TESTS=1 ;;
    --release) RELEASE="$2"; shift ;;
    --no-wait) WAIT=0 ;;
    *) die "unknown option $1" ;;
  esac
  shift
done

mkdir "$RUN_DIR/deploy.lock" 2>/dev/null || die "another deploy is running (remove $RUN_DIR/deploy.lock if not)"
NEW_PID=""
cleanup() {
  rmdir "$RUN_DIR/deploy.lock" 2>/dev/null || true
}
trap cleanup EXIT
T0=$SECONDS

STATUS="$(ctl status 2>/dev/null)" || die "front proxy is not running on :$PUBLIC_PORT – run scripts/start.sh first"
OLD="$(json_get "$STATUS" active.color)"
[ -n "$OLD" ] || die "proxy has no active color: $STATUS"
NEW="$(other "$OLD")"
OLD_PORT="$(port_of "$OLD")" NEW_PORT="$(port_of "$NEW")"
OLD_PID="$(pid_of "$OLD" || true)"
say "active: $OLD :$OLD_PORT (pid ${OLD_PID:-none}, release $(json_get "$STATUS" active.release)); deploying to $NEW :$NEW_PORT"

# the idle color may still be finishing imports from the previous deploy
if p="$(pid_of "$NEW")"; then
  say "$NEW (pid $p) is still draining from the previous deploy, waiting for it to exit"
  end=$((SECONDS + ${GSKT_DRAIN_IMPORT_S:-300} + ${GSKT_DRAIN_VISION_S:-240} + 60))
  while kill -0 "$p" 2>/dev/null && [ $SECONDS -lt $end ]; do sleep 1; done
  kill -0 "$p" 2>/dev/null && die "$NEW (pid $p) did not exit; check $LOGS/web-$NEW.log"
fi

if [ "$SKIP_TESTS" = 0 ]; then
  say "running pre-deploy tests"
  "$ROOT/scripts/predeploy_tests.sh" >"$LOGS/predeploy-tests.log" 2>&1 || { tail -n 30 "$LOGS/predeploy-tests.log"; die "tests failed, nothing changed (log: $LOGS/predeploy-tests.log)"; }
  say "tests passed"
fi

if [ -z "$RELEASE" ]; then
  RELEASE="$(make_release)"
  say "release $(basename "$RELEASE") created"
fi
RELEASE="$(cd "$RELEASE" && pwd)"
REL_ID="$(basename "$RELEASE")" UI="$(ui_of "$RELEASE")"

abort_new() {
  local p
  if p="$(pid_of "$NEW")"; then stop_pid "$p" 30; fi
  tail -n 25 "$LOGS/web-$NEW.log" 2>/dev/null | sed 's/^/    /'
  die "$1 – still serving $OLD, nothing changed"
}

start_color "$NEW" "$RELEASE"
wait_healthy "$NEW_PORT" "$REL_ID" "$NEW" || abort_new "$NEW did not become healthy"
NEW_PID="$(pid_of "$NEW")"
say "$NEW up (pid $NEW_PID, role $(json_get "$(health "$NEW_PORT")" role)), smoke testing"
smoke "$NEW_PORT" "$UI" || abort_new "smoke test failed on $NEW"

SWITCH_AT=$SECONDS
ctl switch "$NEW_PORT" "$NEW" "$REL_ID" >/dev/null || abort_new "proxy switch failed"
say "proxy switched to $NEW"
for _ in 1 2 3 4 5 6; do
  via="$(curl -s -D - -o /dev/null -m 5 "http://127.0.0.1:$PUBLIC_PORT/api/health" | tr -d '\r' | awk -F': ' 'tolower($1)=="x-gskt-upstream"{print $2}')"
  [ "$via" = "$NEW" ] && break
  sleep 0.5
done
if [ "$via" != "$NEW" ]; then
  ctl switch "$OLD_PORT" "$OLD" "$(json_get "$STATUS" active.release)" >/dev/null || true
  abort_new "requests through the proxy are not served by $NEW (got '${via:-nothing}'), switched back"
fi

echo "$(date +%s) $REL_ID $NEW" >>"$RUN_DIR/history"

if [ -n "$OLD_PID" ]; then
  idle="$(ctl wait-idle "$OLD_PORT" 900)"
  say "old $OLD finished its open requests ($(json_get "$idle" waited) s); draining it"
  kill -TERM "$OLD_PID"
  HAND_AT=$SECONDS
  end=$((SECONDS + ${GSKT_DRAIN_VISION_S:-240} + 30))
  until [ "$(json_get "$(health "$NEW_PORT")" role)" = worker ] || [ $SECONDS -ge $end ]; do sleep 0.2; done
  if [ "$(json_get "$(health "$NEW_PORT")" role)" = worker ]; then
    say "image queue handed over to $NEW after $((SECONDS - HAND_AT)) s"
  else
    say "WARNING: $NEW has not taken the worker lease yet (lease: $(lease_owner))"
  fi
  if [ "$WAIT" = 1 ]; then
    end=$((SECONDS + ${GSKT_DRAIN_IMPORT_S:-300} + 60))
    while kill -0 "$OLD_PID" 2>/dev/null && [ $SECONDS -lt $end ]; do sleep 0.5; done
    if kill -0 "$OLD_PID" 2>/dev/null; then
      say "WARNING: old $OLD (pid $OLD_PID) still running; it exits on its own after its imports (log: $LOGS/web-$OLD.log)"
    else
      say "old $OLD exited"
    fi
  fi
else
  say "old $OLD was not running, nothing to drain"
fi

prune_releases
h="$(health "$PUBLIC_PORT")"
say "DONE in $((SECONDS - T0)) s: $NEW :$NEW_PORT release $REL_ID ui $(json_get "$h" ui), role $(json_get "$h" role), queue $(json_get "$h" queue), imports $(json_get "$h" imports)"
