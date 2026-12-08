#!/bin/bash
set -e
cd /home/demer/dmu
mkdir -p data/backups
.venv/bin/python - <<'PY'
import sqlite3, datetime
ts = datetime.datetime.now().strftime('%Y%m%d-%H%M')
src = sqlite3.connect('data/dmu.db')
dst = sqlite3.connect(f'data/backups/dmu-{ts}.db')
src.backup(dst)
dst.close(); src.close()
print('backup ok', ts)
PY
# keep 7 days
find data/backups -name 'dmu-*.db' -mtime +7 -delete
