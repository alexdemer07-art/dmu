# Поиск DMU: один экран, треки + артисты, транслит, скорость, анимация — задачи

Дизайн: [design](2026-12-19-dmu-search-rework-design.md)

### T1 — Переписать серверный поиск: без альбомов, с транслитом, релевантностью и параллельными запросами

**Goal:** `catalog.search` и `/rest/search3` отдают только треки и артистов: без
`/search/album`, без подстановки треклиста альбома, с параллельным оригиналом и
транслитом, релевантной сортировкой и артистами из подходящих треков.
**Touch:** modify `core/app/catalog.py`, `core/app/routes/lists.py`; test `core/tests/test_catalog.py`, `core/tests/test_search3.py`; update comment in `core/app/library.py` (если ссылается на удалённое).
**Done when:**
- [ ] `catalog.search("крапива джаз")` ставит `Krapiva Jazz` выше караоке из кириллического запроса;
- [ ] `catalog.search("крапива")` не зовёт `/search/album` и `/album/*`, `albums == []`, не разворачивает ВИЛЫ, а `Krapiva Jazz` появляется в `artists`, даже если `/search/artist` его не вернул;
- [ ] запросы к Deezer идут конкурентно (барьер-тест без `sleep`-гонки), частичный сбой не роняет весь поиск;
- [ ] `/rest/search3` возвращает `album == []`, треки/артисты сохраняются через `ensure_track`/`ensure_artist`, пустой запрос и фолбэк не сломаны;
- [ ] pytest зелёный: `pwsh -File scripts/test.ps1`.
**Verify:** `pwsh -File scripts/test.ps1` → all tests passed (pytest + node), нужные новые тесты в `core/tests/test_catalog.py` и `core/tests/test_search3.py`.
**Depends on:** —
**Risk / rollback:** боевой `catalog.py`/`routes/lists.py` бэкапить перед деплоем; откат — вернуть два файла и перезапустить `dmu-core`.

### T2 — Убрать фильтры и альбомы из экрана поиска, показывать артистов и треки в одном списке

**Goal:** в мобиле и десктопе один экран поиска без чипов: артисты сверху, треки ниже;
новый ввод отменяет старый запрос, `searching` честно выставляется.
**Touch:** modify `client/sharedUi/.../ui/screens/search/SearchScreen.kt`.
**Done when:**
- [ ] на экране нет чипов «Всё/Треки/Альбомы/Артисты» и нет блока альбомов;
- [ ] при запросе `крапива` выдача показывает артистов (включая `Krapiva Jazz`) и треки;
- [ ] быстрый ввод не даёт устаревшему ответу перезаписать новый (`flatMapLatest`);
- [ ] клиент собирается: `client/gradlew.bat :sharedUi:compileKotlinDesktop :sharedUi:compileDebugKotlinAndroid`.
**Verify:** `client\gradlew.bat :sharedUi:compileKotlinDesktop :sharedUi:compileDebugKotlinAndroid` → BUILD SUCCESSFUL; ручной smoke в desktop: ввод `крапива джаз` → `Krapiva Jazz` в артистах и первых треках.
**Depends on:** T1 (для живого smoke).

### T3 — Показать анимацию призрака во время поиска и обновить подсказки

**Goal:** пока идёт запрос, по центру выдачи крутится 4-кадровый призрак из `build/png`;
подсказки больше не упоминают альбомы.
**Touch:** create `client/sharedUi/src/commonMain/composeResources/drawable/dance_01..04.png`, `client/sharedUi/.../ui/screens/search/SearchGhost.kt`; modify `client/sharedUi/build.gradle.kts`, `client/shared/src/main/i18n/{keys,en,ru,tr,de}.json`, `core/web/index.html`.
**Done when:**
- [ ] во время `searching` по центру экрана видна циклическая анимация 4 кадров (~170 мс/кадр);
- [ ] подсказка поиска в приложении — «Поиск треков и артистов» (и аналоги en/tr/de), в вебе — «Найти трек или исполнителя»;
- [ ] неиспользуемые ключи `searchAll`/`searchAlbums` удалены из всех json и `keys.json` без ошибок генерации;
- [ ] desktop и Android-варианты `sharedUi` компилируются.
**Verify:** `client\gradlew.bat :sharedUi:compileKotlinDesktop :sharedUi:compileDebugKotlinAndroid` → BUILD SUCCESSFUL; ручной smoke desktop: при вводе запроса видна анимация, после ответа — выдача.
**Depends on:** T2.

### T4 — Полный прогон и проверка сборок перед деплоем

**Goal:** весь набор тестов проекта и клиентские тесты зелёные.
**Touch:** test только (без правок логики, кроме починки найденного).
**Done when:**
- [ ] `pwsh -File scripts/test.ps1` → all tests passed;
- [ ] `client\gradlew.bat :shared:test` → BUILD SUCCESSFUL;
- [ ] ручной smoke desktop-поиска: `крапива`, `крапива джаз`, `krapiva jazz`, `вилы` — артист/треки на месте, альбомов нет.
**Verify:** `pwsh -File scripts/test.ps1` и `client\gradlew.bat :shared:test`.
**Depends on:** T1, T2, T3.
**Risk / rollback:** деплой на VPS (`catalog.py`, `routes/lists.py` + restart `dmu-core`) и пересборка APK/desktop — отдельным шагом после подтверждения.
