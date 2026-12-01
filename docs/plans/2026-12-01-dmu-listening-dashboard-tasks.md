# Дашборд прослушиваний — tasks

Дизайн: [2026-12-01-dmu-listening-dashboard-design.md](2026-12-01-dmu-listening-dashboard-design.md).
Все пути — от `02_Projects/Dmu/`. Полный прогон: `pwsh -File scripts/test.ps1`
(внутри `.venv`, поэтому одиночный тест — `.venv\Scripts\python.exe -m pytest core/tests/<файл> -q`).

### T1 — Завести таблицу `listens` миграцией v8

**Goal:** при старте сервиса база получает таблицу замеров, а старые базы
обновляются без потери данных.
**Touch:** modify `core/app/db.py`; test `core/tests/test_listens.py`.
**Done when:**
- [ ] v7-база после `init_db` имеет `listens` с колонками `seconds`, `completed`, `source`, `device` и оба индекса, `PRAGMA user_version = 8`;
- [ ] свежая база создаётся сразу с этой таблицей;
- [ ] тест `test_schema_creates_listens` зелёный.
**Verify:** `.venv\Scripts\python.exe -m pytest core/tests/test_listens.py -q` → `1 passed`
**Depends on:** —

### T2 — Запись, чистка и агрегаты (без HTTP)

**Goal:** модуль `app/listens.py` умеет записать замер, выкинуть старше 30 дней
и посчитать весь JSON дашборда.
**Touch:** create `core/app/listens.py`; test `core/tests/test_listens.py`,
`core/tests/test_listens_retention.py`.
**Done when:**
- [ ] `record(conn, user_id, track_id, seconds, completed, source, device, now)` пишет строку и отбрасывает `seconds <= 0` и неизвестный `source`;
- [ ] `device_label("...Android...")` → `Android`, пустой UA → `неизвестно` (граничные: `None`, мусор);
- [ ] `prune(conn, now, keep_days=30)` удаляет 31-дневную строку, оставляет 29-дневную и ровно 30-дневную;
- [ ] `summary(conn, now)` отдаёт `users/days/hours/top_artists/top_tracks/sources/devices/now` и суммы минут совпадают с руками посчитанной фикстурой.
**Verify:** `.venv\Scripts\python.exe -m pytest core/tests/test_listens.py core/tests/test_listens_retention.py -q` → все зелёные, включая ровно-30-дней
**Depends on:** T1

### T3 — HTTP: приём замеров и owner-only статистика

**Goal:** `POST /api/listens` пишет замер авторизованного пользователя,
`GET /api/admin/stats` отдаёт сводку только владельцу.
**Touch:** create `core/app/routes/usage.py`; modify `core/app/main.py`;
test `core/tests/test_listens.py`.
**Done when:**
- [ ] логин → `POST /api/listens {seconds: 42, source: "web"}` → 200, в базе строка с `seconds=42`, `source=web`, `device` из UA запроса;
- [ ] `seconds: 0`, `seconds: -5`, `seconds: "abc"`, `source: "ftp"` → ошибка Subsonic-конверта, строк в базе 0;
- [ ] пользователь с ролью `user` получает 403 на `/api/admin/stats`, владелец — 200 и JSON со ключами из T2;
- [ ] без cookie оба роута отвечают Subsonic-ошибкой (код 10 «нет параметра u», а не 200 с данными).
**Verify:** `.venv\Scripts\python.exe -m pytest core/tests/test_listens.py -q` → зелёный
**Depends on:** T2

### T4 — Страница `/admin`

**Goal:** по ссылке `https://music.demerdxbx.ru/admin` открывается тёмный
дашборд, который рисует цифры и честно говорит «нужен вход» без сессии.
**Touch:** create `core/web/admin.html`, `core/web/admin.mjs`; modify `core/app/main.py`; test `core/tests/test_web.py`.
**Done when:**
- [ ] `GET /admin` → 200, `content-type: text/html`, отдаётся до монтирования статики;
- [ ] без сессии страница показывает «нужен вход владельца» и ссылку на `/`;
- [ ] с сессией владельца видны: онлайн, таблица людей, столбики по дням, топ артистов и треков, разбивка web/phone;
- [ ] `node --check core/web/admin.mjs` чистый.
**Verify:** `.venv\Scripts\python.exe -m pytest core/tests/test_web.py -q` + `node --check core/web/admin.mjs`
**Depends on:** T3

### T5 — Веб-плеер считает минуты

**Goal:** реальное прослушивание в браузере попадает в `listens`.
**Touch:** modify `core/web/app.mjs`; test `core/web/tests/listen.test.mjs`.
**Done when:**
- [ ] накопление идёт только по медиавремени: перемотка вперёд и пауза не добавляют секунд (проверяется чистой функцией на моке событий);
- [ ] пакет уходит по 30 секунд, при паузе/смене трека/`pagehide` — остаток, но не меньше 5 секунд;
- [ ] `ended` ставит `completed: true`, ошибка сети не ломает воспроизведение и не всплывает в UI;
- [ ] `node --check core/web/app.mjs` чистый, `node --test core/web/tests/*.test.mjs` зелёный.
**Verify:** `node --test core/web/tests/listen.test.mjs`
**Depends on:** T3

### T6 — Телефон отдаёт секунды через Subsonic

**Goal:** скролл с `submission=true` пишет замер с длительностью трека.
**Touch:** modify `core/app/routes/annotation.py`; test `core/tests/test_listens.py`.
**Done when:**
- [ ] `scrobble?id=tr_1&submission=true` → строка в `listens` с `seconds = tracks.duration`, `completed=1`, `source=phone`;
- [ ] `submission=false` → строки нет, `plays` пишется как раньше;
- [ ] трек без `duration` → замер не пишется, ответ всё равно 200.
**Verify:** `.venv\Scripts\python.exe -m pytest core/tests/test_listens.py -q`
**Depends on:** T2

### T7 — Полный прогон, деплой, проверка на боевом

**Goal:** дашборд работает на `music.demerdxbx.ru` и открывается у Demer в браузере.
**Touch:** deploy `core/app/{db,main,listens}.py`, `core/app/routes/{usage,annotation}.py`, `core/web/{admin.html,admin.mjs,listen.mjs,app.mjs,lib.mjs,sw.js}`.
**Done when:**
- [ ] `pwsh -File scripts/test.ps1` зелёный и называет число тестов (688 pytest + 62 node);
- [ ] `systemctl is-active dmu-core` → `active`, в логе нет трейсбека миграции;
- [ ] `curl -o /dev/null -w '%{http_code}' https://music.demerdxbx.ru/admin` → `200`;
- [ ] `curl` без cookie на `/api/admin/stats` → Subsonic-конверт `status: failed`;
- [ ] после прослушивания трека в вебе `/api/admin/stats` прибавляет минуты.
**Verify:** smoke-команды выше, отчёт с числами
**Depends on:** T4, T5, T6
**Risk / rollback:** бэкап `data/dmu.db` перед рестартом; откат — вернуть прежние
файлы и `PRAGMA user_version = 7` (таблица `listens` останется мёртвой, вреда нет).

## Догон после ревью Demer (2026-12-02)

Четыре правки по итогам вопросов «запаролено ли и как часто обновляется».

### T8 — Заголовки безопасности на `music`

**Goal:** у домена музыки те же защитные заголовки, что у основного.
**Done when:** `curl -D -` на `https://music.demerdxbx.ru/admin` отдаёт `strict-transport-security`, `x-frame-options`, `x-content-type-options`, `referrer-policy`.
**Verify:** `curl -s -D - -o /dev/null https://music.demerdxbx.ru/admin | grep -i strict` → одна строка.
**Грабля:** Caddyfile смонтирован **файлом** (`/home/demer/n8n/Caddyfile → /etc/caddy/Caddyfile`). `mv` подменяет inode, контейнер продолжает читать старую версию; после правки — `docker restart caddy`, не `caddy reload`.

### T9 — Телефон закрывает трек следующим скроблом

**Goal:** `submission=false`-клиенты (Tempus, DSub) попадают в журнал.
**Done when:** два старта разных треков дают ровно один `listens` с `source=phone` и длительностью первого; дубли старта того же трека дают один; `completed=1` не задваивается; скробл старше 6 часов не закрывается; повтор после длительности зачитывается.
**Verify:** `.venv\Scripts\python.exe -m pytest core/tests/test_listens.py -q -k phone`

### T10 — Потолок и лимит на приём замеров

**Goal:** статистику нельзя нарисовать себе вручную.
**Done when:** `seconds > 3600` → ошибка кода 10; 121-й пакет за минуту → ошибка 50, в базе ровно 120 строк.
**Verify:** `.venv\Scripts\python.exe -m pytest core/tests/test_listens.py -q -k "clamped or rate_limited"`

### T11 — Смена пароля и `kick` рвут сессии

**Goal:** утёкший пароль меняется вместе с доступом; потерянное устройство отключается без смены пароля.
**Done when:** после `set_password` старый cookie получает отказ; `scripts_users kick dasha` печатает число закрытых сессий и обнуляет таблицу `sessions` этого человека.
**Verify:** `.venv\Scripts\python.exe -m pytest core/tests/test_users.py core/tests/test_scripts_users.py -q -k "revokes or kick"`

**Итог прогона:** 697 pytest + 62 node зелёные; на боевом пара скроблов временного пользователя дала `listens` на 240 с `source=phone`, затем пользователь удалён вместе с данными.
