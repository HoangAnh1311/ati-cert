#!/usr/bin/env bash
# Zero-downtime rollback: deploy the release that was active before the current one (or the one given) to the idle color.
#   scripts/rollback.sh [<release-id>]
. "$(dirname "$0")/lib.sh"

CURRENT="$(json_get "$(ctl status 2>/dev/null || true)" active.release)"
if [ $# -gt 0 ]; then
  TARGET="$1"
else
  [ -f "$RUN_DIR/history" ] || die "no deploy history in $RUN_DIR/history"
  TARGET="$(awk '{print $2}' "$RUN_DIR/history" | grep -vxF "$CURRENT" | tail -n 1 || true)"
fi
[ -n "$TARGET" ] || die "no earlier release to roll back to"
[ -d "$RELEASES/$TARGET" ] || die "release $TARGET not found in $RELEASES"
say "rolling back $CURRENT -> $TARGET"
exec "$ROOT/scripts/deploy.sh" --skip-tests --release "$RELEASES/$TARGET"
