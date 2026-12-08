#!/bin/bash
# Проверка целостности dmu.db. Если БД битая — громкая запись в journal (/alert).
cd /home/demer/dmu || exit 0
mkdir -p logs
ok=$(/home/demer/dmu/.venv/bin/python - <<'PY'
import sqlite3
try:
    c = sqlite3.connect('data/dmu.db')
    r = c.execute('PRAGMA integrity_check').fetchone()[0]
    c.close()
    print('ok' if r == 'ok' else 'broken')
except Exception:
    print('broken')
PY
)
if [ "$ok" != "ok" ]; then
    newest=$(ls -1t data/backups/dmu-*.db 2>/dev/null | head -1)
    logger -t dmu-health -p user.err "dmu.db integrity FAILED; newest backup: ${newest:-none}"
    echo "$(date -u +%FT%TZ) DB BROKEN backup=${newest:-none}" >> logs/db-health.log
fi
