# Импорт плейлиста Яндекс Музыки по ссылке — задачи

Дизайн: [2026-12-08-dmu-yandex-link-import-design.md](2026-12-08-dmu-yandex-link-import-design.md)

Сервер не меняется: клиент зовёт существующие `/api/import/resolve` и `/api/import/commit`.

### T1 — Разбор ссылки и ответа Яндекса (сделано)

**Goal:** по ссылке получать строки «Артист - Название» без сети в тестах.
**Touch:** `client/shared/src/main/kotlin/com/ozgen/navicloud/core/yandex/YandexPlaylist.kt`, `client/shared/src/test/kotlin/com/ozgen/navicloud/core/yandex/{YandexPlaylistTest,FakeHttp}.kt`.
**Done when:**
- [x] `…/playlists/<uuid>`, `…/users/<логин>/playlists/<номер>` разбираются, query отбрасывается;
- [x] альбом, трек, чужой домен, мусор → `null`;
- [x] `tracks[]` → строки, без артиста/названия выбрасываются, дубли схлопываются, потолок 300;
- [x] 451 → VPN, 404/403 → PRIVATE, 5xx → UPSTREAM, пусто → EMPTY;
- [x] `YandexPlaylistTest`: 8 тестов зелёные.
**Verify:** `client\gradlew.bat :shared:test` → `BUILD SUCCESSFUL`, 28 тестов, 0 падений.
**Depends on:** —

### T2 — Импорт на клиенте (сделано)

**Goal:** ссылка → библиотека, исходя из одного типа результата.
**Touch:** `client/shared/src/main/kotlin/com/ozgen/navicloud/data/YandexImport.kt`, `…/core/network/{DmuApi.kt,dto/ImportDtos.kt}`, `…/core/network/SubsonicClient.kt` (соединение `dmu` + таймаут 180 с).
**Done when:**
- [x] `run(url)` возвращает `Done` с числами (`lines`, `resolved`, `added`, `queued`) или `Failed` с причиной;
- [x] ни одно исключение не покидает функцию;
- [x] `/api/import/…` ходит с теми же `u`+`t`+`s`, что и `/rest`;
- [x] компилируется для Android и desktop.
**Verify:** `client\gradlew.bat :app:compileDebugKotlin :desktop:compileKotlin` → `BUILD SUCCESSFUL`.
**Depends on:** T1

### T3 — Экран импорта и вход в него (сделано)

**Goal:** на телефоне и ПК есть экран «Импорт из Яндекс Музыки» с полем ссылки, гайдом и понятными ошибками.
**Touch:** `client/sharedUi/…/ui/screens/import/ImportScreen.kt`, `…/ui/NaviCloudRoot.kt` (маршрут `import`), `…/ui/screens/library/LibraryScreen.kt` (иконка в шапке), `client/shared/src/main/i18n/*.json`.
**Done when:**
- [x] иконка в «Библиотеке» открывает экран, назад возвращает;
- [x] под кнопкой идут этапы и отчёт с числами;
- [x] гайд «как сделать публичным» свёрнут и раскрывается сам на 404;
- [x] строка про VPN и 451 видна всегда;
- [x] 19 строк есть во всех четырёх языках (`keys.json` совпадает).
**Verify:** `client\gradlew.bat :desktop:compileKotlin :app:compileDebugKotlin` → `BUILD SUCCESSFUL`; ручной smoke — ниже.
**Depends on:** T2

### T6 — Хотфикс: `resolve` без `status` (сделано)

**Goal:** импорт по ссылке перестаёт падать с «Сервер не принял импорт» на любом плейлисте.
**Touch:** `core/app/routes/api.py` (`import_resolve` → `"status": "ok"`), `core/tests/test_import.py`, `client/shared/…/dto/ImportDtos.kt` (`status: String? = null`, `accepted`), `…/data/YandexImport.kt`, `client/shared/src/test/…/network/ImportResolveDtoTest.kt`.
**Done when:**
- [x] прод-`resolve` отдаёт `"status": "ok"` (задеплоено 2026-12-08, бэкап `api.py.bak-20261208-import-status`) — установленные 0.1.24 работают без пересборки;
- [x] клиент считает ответ без `status` успехом (совместимость со старым сервером);
- [x] `test_resolve_endpoint_matches_through_catalog` утверждает `status == "ok"` (без строки — красный);
- [x] `ImportResolveDtoTest`: 3 теста, реальный payload без `status`, `ok`, `failed`, `{}`; без правки DTO — 2 красных;
- [x] `:shared:test` — 31 тест, 0 падений; `pytest core/tests/test_import.py` — 19 тестов.
**Verify:** `client\gradlew.bat :shared:test`; `cd core && ..\.venv\Scripts\python.exe -m pytest tests\test_import.py -q`.
**Depends on:** T2

### T4 — Проверка на устройстве (не сделано)

**Goal:** в живом приложении импорт публичного плейлиста доходит до очереди.
**Touch:** `client/scripts/build_apk.ps1` → `build/DMU.apk`.
**Done when:**
- [ ] публичная ссылка (`/playlists/ge.…` или `/users/<логин>/playlists/<номер>`) даёт отчёт с ненулевыми числами;
- [ ] приватная ссылка даёт 404 и раскрытый гайд;
- [ ] с включённым VPN на телефоне — ошибка 451;
- [ ] треки появляются в «Любимом» и качаются.
**Verify:** ручной smoke на телефоне и в desktop-сборке; APK — `pwsh -File scripts/build_apk.ps1`.
**Depends on:** T3

### T5 — Полный прогон перед выкаткой (не сделано)

**Goal:** убедиться, что наборы зелёные целиком.
**Done when:**
- [ ] `client\gradlew.bat :shared:test` — 28 тестов;
- [ ] `pwsh -File scripts/test.ps1` — серверный набор (697 pytest + 62 node на момент 2026-12-01);
- [ ] `git status` чистый после коммита.
**Verify:** обе команды → `BUILD SUCCESSFUL` / все тесты пройдены, числа названы.
**Depends on:** T4
