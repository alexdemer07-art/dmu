# Статистика прослушивания — tasks

Дизайн: [2026-12-22-dmu-listening-stats-design.md](2026-12-22-dmu-listening-stats-design.md).

### T1 — Хранилище и модуль статистики

**Goal:** `stats_daily`/`stats_monthly` и чистый модуль `stats.py` умеют писать прослушивание,
сворачивать старое и считать сводку за календарный период.
**Touch:** create `core/app/stats.py`, modify `core/app/db.py` (schema v15 + backfill),
create `core/tests/test_stats.py`, modify `core/app/track_genres.py` (эффективный primary-жанр).
**Done when:**
- [ ] `init_db` на базе v14 поднимает v15, создаёт таблицы, заполняет из `listens` (≥30 с
      сессии) и `completed plays` 30–180 дней без двойного счёта, повтор идемпотентен;
- [ ] `record_play` делает upsert за МСК-день, часы из `tracks.duration` с fallback;
- [ ] `summary` отдаёт summary/top_genres/top_artists/top_tracks/activity/changes и
      изолирует пользователей;
- [ ] `rollup` переносит daily→monthly старше 400 дней и идемпотентен;
- [ ] `pytest core/tests/test_stats.py` зелёный.
**Verify:** `cd 02_Projects/Dmu/core && ..\..\..\..\..` → см. команду ниже; фактически
`pwsh -File 02_Projects/Dmu/scripts/test.ps1` (или точечный pytest) → exit 0.
**Depends on:** —
**Risk / rollback:** миграция только добавляет таблицы; ошибка бэкфилла не должна ломать
старт (лог + флаг в meta).

### T2 — Приём 30-секундных прослушиваний на сервере

**Goal:** пакет `/api/listens` с `qualified` и сторонние Subsonic-скроллы пишут в
`stats_daily`, не ломая существующий `listens`/волну.
**Touch:** modify `core/app/routes/usage.py`, `core/app/routes/annotation.py`,
`core/app/main.py` (rollup на старте), create `core/tests/test_stats_routes.py`.
**Done when:**
- [ ] `qualified=true` + `track_id` создаёт/инкрементирует `stats_daily`; без флага — нет;
- [ ] `scrobble(submission=true)` без `reportsTime` и телефонный close при ≥30 с
      учитываются; native `reportsTime=true` не двоится;
- [ ] `GET /api/stats/me` требует auth, проверяет период и отдаёт только данные сессии;
- [ ] ошибки записи статистики не роняют `/api/listens`;
- [ ] `pytest core/tests/test_stats_routes.py` зелёный.
**Verify:** `pwsh -File 02_Projects/Dmu/scripts/test.ps1` → exit 0.
**Depends on:** T1.
**Risk / rollback:** двойной счёт сторонних клиентов — покрыт тестами; фича выключается
игнорированием `qualified`.

### T3 — Флаг `qualified` в метрах клиентов (KMP + веб)

**Goal:** Android, Windows и веб выставляют `qualified` один раз на трек после 30 с.
**Touch:** modify `client/shared/.../playback/ListenMeter.kt`, `PlayerPorts.kt`,
`core/network/DmuApi.kt`, `MusicRepository.kt`, Android `PlaybackService.kt`, desktop
`MpvPlayerController.kt`, `core/web/listen.mjs`, `core/web/sw.js`; tests
`ListenMeterTest.kt`, `core/web/tests/listen.test.mjs` (+ существующие фейки).
**Done when:**
- [ ] `ListenPacket`/`ListenRequest` несут `qualified`; метр ставит его один раз после 30 с
      сессии, не на `end(false)`-превью и не повторяет после flush;
- [ ] `switchTo` сбрасывает порог для нового трека;
- [ ] веб-метр делает то же, версия оболочки поднята;
- [ ] `:shared:test` и `node --test core/web/tests` зелёные.
**Verify:** `client\gradlew.bat :shared:test :desktop:test` и `node --test
02_Projects/Dmu/core/web/tests` → exit 0.
**Depends on:** T2 (для приёма поля; сам клиент можно собирать и раньше).
**Risk / rollback:** старые версии просто не шлют поле; тесты покрывают повтор/сброс.

### T4 — DTO, репозиторий и кеш статистики в KMP

**Goal:** клиентский `shared` умеет запрашивать `/api/stats/me`, разбирать ответ и кешировать
по периоду.
**Touch:** create `client/shared/.../core/network/dto/StatsDtos.kt`, domain-модели,
modify `DmuApi.kt`, `MusicRepository.kt`; create `StatsMappingTest.kt`.
**Done when:**
- [ ] `stats(period, force)` возвращает доменные модели для week/month/year, ошибки
      `status=failed` превращает в исключение;
- [ ] кеш с TTL и офлайн-fallback работают через `cached(...)`;
- [ ] DTO с дефолтами парсит ответы без новых полей и с пустыми списками;
- [ ] `:shared:test` зелёный.
**Verify:** `client\gradlew.bat :shared:test` → exit 0.
**Depends on:** T2 (контракт ответа), T3 (сериализация).
**Risk / rollback:** новые поля аддитивны; старый сервер даёт понятную ошибку.

### T5 — Экран статистики в sharedUi

**Goal:** пользователь открывает экран статистики, переключает период, видит сводку, жанры,
топы, активность и изменения; артист открывается, трек играет.
**Touch:** create `client/sharedUi/.../ui/screens/stats/StatsScreen.kt`, modify
`NaviCloudRoot.kt` (route `stats`), i18n JSON (keys/en/tr/de/ru), при необходимости
компоненты чартов.
**Done when:**
- [ ] экран доступен по маршруту `stats`, есть состояние загрузки/ошибки/пустое/данные;
- [ ] переключатель «Неделя/Месяц/Год» перезагружает данные;
- [ ] донат жанров, график активности, топ артистов (→ `artist/{id}`), топ треков
      (→ воспроизведение списка) и блок изменений отрисованы в текущей теме;
- [ ] сборка sharedUi/desktop/Android компилируется.
**Verify:** `client\gradlew.bat :shared:test :desktop:test` + `:desktop:compileKotlin`
(и ручной smoke в Windows-клиенте после сборки).
**Depends on:** T4.
**Risk / rollback:** UI-изменения изолированы новым экраном; откат — убрать route/пункт.

### T6 — Пункт «Статистика прослушивания» в настройках Android и Windows

**Goal:** из настроек обоих клиентов открывается экран статистики.
**Touch:** modify `ServersScreen.kt`, `DesktopSettings.kt`; i18n строки.
**Done when:**
- [ ] в секции библиотеки настроек Android и Windows есть пункт «Статистика прослушивания»
      с иконкой и переходом на `stats`;
- [ ] кнопка «назад» возвращает в настройки;
- [ ] обе платформы собираются.
**Verify:** `client\gradlew.bat :desktop:compileKotlin` + `assembleDebug` (или проектная
сборка APK) → exit 0; ручной smoke: Настройки → Статистика прослушивания → экран открыт.
**Depends on:** T5.
**Risk / rollback:** пункт — одна строка; откат удалением строки.

### T7 — Полный прогон тестов, документация и деплой

**Goal:** все наборы зелёные, документация отражает схему v15 и фичу, сервер и клиенты
выкачены.
**Touch:** modify `README.md`, `STATUS.md`, `core/README.md` (схема/эндпоинт/retention),
при необходимости `TECH_DEBT.md`; commit + push; deploy `dmu-core` на VPS; сборка и
публикация APK/Windows.
**Done when:**
- [ ] `pwsh -File 02_Projects/Dmu/scripts/test.ps1` зелёный с числом тестов;
- [ ] `client\gradlew.bat :shared:test :desktop:test` зелёный;
- [ ] `/api/stats/me?period=month` на проде отвечает `status=ok`, миграция v15 применена;
- [ ] приложение обновлено/собрано, пункт настроек открывает статистику на реальном сервере;
- [ ] изменения закоммичены и запушены.
**Verify:** команды выше + `curl`/smoke против `music.demerdxbx.ru` → `status=ok`.
**Depends on:** T1–T6.
**Risk / rollback:** деплой — обычный рестарт systemd; откат кода не ломает БД v15
(новые таблицы аддитивны), бэкап базы перед миграцией.
