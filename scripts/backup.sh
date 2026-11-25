#!/bin/bash
# Daily SQLite backup (certificates, learned labels, catalog); keeps the last 14 days. Images are not stored.
cd "$(dirname "$0")/.." || exit 1
mkdir -p backups
.venv/bin/python -c "import sqlite3,time; s=sqlite3.connect(\"data/gskt.db\"); d=sqlite3.connect(time.strftime(\"backups/gskt-%Y%m%d.db\")); s.backup(d)"
ls -1t backups/gskt-*.db | tail -n +15 | xargs -r rm -f
