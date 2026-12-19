#!/bin/bash
set -e
cd /home/demer/dmu
mkdir -p data/backups
.venv/bin/python - <<'PY'
import sqlite3, datetime, glob, os, collections
ts = datetime.datetime.now().strftime('%Y%m%d-%H%M')
src = sqlite3.connect('data/dmu.db')
dst = sqlite3.connect(f'data/backups/dmu-{ts}.db')
src.backup(dst)
dst.close(); src.close()
print('backup ok', ts)

# Retention: 12 latest hourly backups + the last backup of each of the 7
# previous days (~1.1 GB). A plain `-mtime +7 -delete` kept 168 x 59 MB and
# filled the 19 GB server disk to 96% (2026-12-15).
files = sorted(glob.glob('data/backups/dmu-*.db'))
keep = set(files[-12:])
byday = collections.defaultdict(list)
for f in files:
    byday[os.path.basename(f).split('-')[1]].append(f)
for d in sorted(byday)[:-1][-7:]:
    keep.add(byday[d][-1])
for f in files:
    if f not in keep:
        os.remove(f)
print('kept', len(keep), 'backups')
PY
