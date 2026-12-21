#!/bin/bash
# Double-click in Finder to pair this Mac's default browser. No secret is saved to disk.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ -z "${GSKT_PUBLIC_URL:-}" ]]; then
  read -r -p "ATICert web address (https://…): " GSKT_PUBLIC_URL
  export GSKT_PUBLIC_URL
fi
bash scripts/astra.sh start
url=$(bash scripts/astra.sh pair)
open "$url"
