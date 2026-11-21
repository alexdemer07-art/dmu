# Как развёрнуто на VPS

Живёт на эстонском VPS (`demer-ee` → `demer@141.98.166.76`), без Docker: venv + systemd.
Аудио там не хранится, только состояние и справочник.

## Файлы

| Что | Где |
|---|---|
| Код | `/home/demer/dmu/app` |
| Настройки (логин, пароль, адрес) | `/home/demer/dmu/.env` (права 600) |
| База SQLite | `/home/demer/dmu/data/dmu.db` |
| Окружение | `/home/demer/dmu/.venv` (~57 МБ) |
| Юнит | `/etc/systemd/system/dmu-core.service` (копия в [dmu-core.service](dmu-core.service)) |
| Блок Caddy | `/home/demer/n8n/Caddyfile`, в конце (копия в [caddy-music.conf](caddy-music.conf)) |

## Почему слушает 172.18.0.1

Caddy работает в контейнере, поэтому `127.0.0.1` ему недоступен. Слушаем docker-мост
`172.18.0.1:8080` — из интернета этот адрес не виден, снаружи открыт только Caddy на 443.
Порт 8090 там же зарезервирован под обратный SSH-туннель из ПК.

## Управление

```bash
sudo systemctl status dmu-core
sudo systemctl restart dmu-core
sudo journalctl -u dmu-core -n 30
curl -s http://172.18.0.1:8080/healthz
```

## Обновление кода

С ПК, из `02_Projects/Dmu`. Раскладка зафиксирована в [layout.py](layout.py) — её
проверяет `core/tests/test_deploy_layout.py`, собирая временный «сервер». Без
`worker/hitmo.py` сервис поднимется, но кириллица уедет на YouTube: в
`journalctl` будет один `ERROR` про отсутствующий модуль.

```powershell
scp -r core\app core\web demer-ee:/home/demer/dmu/
scp core\requirements.txt demer-ee:/home/demer/dmu/
ssh demer-ee "mkdir -p /home/demer/dmu/worker"
scp worker\__init__.py worker\hitmo.py demer-ee:/home/demer/dmu/worker/
ssh demer-ee "sudo systemctl restart dmu-core"
```

## Замеры (2026-11-15)

- RAM сервиса: **37 МБ** (лимит в юните — 200 МБ, бюджет — 80 МБ).
- scrypt: ~16 МБ на проверку пароля, одновременно не больше 3 (семафор в
  `app/security.py`) — иначе дюжина логинов упирается в `MemoryMax` и получает OOM-kill.
- Диск: **57 МБ** всего (`.venv`). Свободно на диске VPS осталось 2.2 ГБ.
- TLS: сертификат Let's Encrypt на `music.demerdxbx.ru` получен Caddy автоматически.
- Smoke-проверка по HTTPS: 10 из 10 OK.

## Замеры (2026-11-21, партия «быстрый повтор»)

- После рестарта: RAM **44 МБ**, пик с момента старта 44.1 МБ (было 89 МБ у процесса,
  жившего сутками, — рестарт сам по себе возвращает память).
- Диск не изменился: 6.2G / 8.7G, свободно 2.5 ГБ. Код партии — ~140 КБ, новых
  зависимостей нет, миграции нет.
- Повтор (`core/scripts/smoke_sources.py` на самом сервере): YouTube 0.45 → 0.05 с,
  HitMo 0.63 → 0.24 с. Холодный поиск остался 18.4 с (YouTube) и 0.6 с (HitMo).
- Бэкап прежнего кода для отката: `/home/demer/dmu/app.bak-20261121`,
  `/home/demer/dmu/web.bak-20261121` (откат — `rm -rf app web && mv app.bak-… app` и
  `systemctl restart dmu-core`). Скрипт замера лежит на сервере в
  `/home/demer/dmu/core/scripts/smoke_sources.py`; он пишет во временную базу и прод не трогает.

## Пароль

Пароль владельца задаётся один раз при первом запуске (`DMU_PASSWORD` в `.env`), дальше
меняется только командой — окружение пароль живого пользователя не переписывает.

Смена пароля (спросит дважды, ввод не эхо-выводится, в логи не попадает):

```bash
cd /home/demer/dmu
set -a; . ./.env; set +a          # DMU_SECRET_KEY и DMU_DB_PATH из того же .env, что у сервиса
.venv/bin/python -m app.tools.passwd --user demer
```

Команда работает и при лежащем сервисе: она ходит в SQLite напрямую. Перезапуск не нужен —
кеш успешных проверок привязан к хешу пароля, поэтому старый пароль перестаёт приниматься
сразу. Меняются оба секрета: и `p`, и `t`+`s`.

`DMU_PASSWORD=changeme` и пустой пароль bootstrap **не примет**: сервис не поднимется и
скажет, как сгенерировать пароль (`python -c "import secrets;print(secrets.token_hex(32))"`).

Посмотреть, что стоит в `.env` (сам пароль оттуда лучше не печатать в чат):

```bash
ssh demer-ee "grep DMU_PASSWORD /home/demer/dmu/.env"
```
