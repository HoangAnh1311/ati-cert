#!/usr/bin/env bash
# Offline tests deploy.sh runs before starting a new release (no GPU, no network, no server ports).
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${GSKT_VENV:-$PWD/.venv}/bin/python"
for t in test_markers test_sn_columns test_sequence test_fuse test_boxes; do
  echo "== labels/$t"; "$PY" "tests/labels/$t.py"
done
"$PY" tests/importset/make.py
"$PY" tests/importset/make_variants.py
for t in test_grounding test_replay test_structure; do
  echo "== importset/$t"; (cd tests/importset && "$PY" "$t.py")
done
echo "== all pre-deploy tests passed"
