# Переключатель «Скачивать лайкнутые треки» — задачи

Дизайн: [2026-12-08-liked-downloads-switch-design.md](2026-12-08-liked-downloads-switch-design.md).
Полный прогон клиента: `client\gradlew.bat :shared:test`. Серверные тесты этим изменением не
затрагиваются, но перед релизом — `pwsh -File scripts/test.ps1`.

### T1 — Стереть всё одной операцией

**Goal:** после «Удалить все скачанные треки» очередь не продолжает качать и записи не возвращаются.
**Touch:** modify `client/shared/src/main/kotlin/com/ozgen/navicloud/data/UiPorts.kt`,
`client/app/src/main/java/com/ozgen/navicloud/data/DownloadRepository.kt`,
`client/desktop/src/main/kotlin/com/ozgen/navicloud/desktop/DesktopDownloads.kt`.
**Done when:**
- [x] `DownloadsPort.wipeAll()` останавливает очередь, обрывает активный запрос, удаляет файлы и записи, сбрасывает `active`/`busy` (Android — и `DownloadService`).
- [x] На десктопе файл, который держит плеер, уходит в `pendingDeletes` (`settings.json`) и удаляется при следующем старте; после стирания `totalCount == 0`.
- [x] `clearAll()` ведёт себя как раньше (кнопка «Удалить» не меняется).
**Verify:** `client\gradlew.bat :desktop:compileKotlin` и `client\gradlew.bat :app:compileDebugKotlin` → BUILD SUCCESSFUL.
**Depends on:** —
**Risk / rollback:** неверный порядок «удалить файл → убрать запись» оставляет мусор; откат — вернуть методы, `wipeAll` не вызывается ниоткуда.

### T2 — Правило в `LikeDownloads` и его тест

**Goal:** при выключенном флаге ни лайк, ни снятие лайка, ни старт не трогают устройство; при включении — докачивается всё любимое, которого нет.
**Touch:** modify `client/shared/src/main/kotlin/com/ozgen/navicloud/data/LikeDownloads.kt`,
`client/shared/build.gradle.kts`, `client/gradle/libs.versions.toml`;
create `client/shared/src/test/kotlin/com/ozgen/navicloud/data/LikeDownloadsTest.kt`.
**Done when:**
- [x] Конструктор: `enabled: StateFlow<Boolean> = MutableStateFlow(false)`, `starred: suspend () -> List<Song>`; в тестах используется `scope`/`delayMs` без реального времени.
- [x] `Liked` при выкл — ноль вызовов `enqueue`; `Unliked` при выкл — ноль `cancel`/`delete`; `syncMissing` при выкл — ноль `enqueue`.
- [x] Переход выкл→вкл ставит в очередь `starred − downloadedIds`, повторное включение не дублирует.
- [x] `LikeDownloadsTest` (5+ кейсов, включая границу «выкл → лайк → вкл») зелёный.
**Verify:** `client\gradlew.bat :shared:test --tests "com.ozgen.navicloud.data.LikeDownloadsTest"` → BUILD SUCCESSFUL, тесты не пропущены.
**Depends on:** —
**Risk / rollback:** флаг читается асинхронно — лайк сразу после включения может не попасть в очередь; лечится повторным синком при старте, поэтому терпимо.

### T3 — Android: галочка в настройках

**Goal:** на телефоне в «Настройки → Загрузки» есть переключатель, выкл стирает скачанное после подтверждения, вкл докачивает любимое.
**Touch:** modify `client/app/src/main/java/com/ozgen/navicloud/data/SettingsRepository.kt`,
`client/app/src/main/java/com/ozgen/navicloud/MainActivity.kt`,
`client/app/src/main/java/com/ozgen/navicloud/ui/screens/servers/ServersScreen.kt`,
`client/sharedUi/src/commonMain/kotlin/com/ozgen/navicloud/ui/Platform.kt`,
`client/shared/src/main/i18n/{keys,en,ru,de,tr}.json`.
**Done when:**
- [x] Ключ `download_liked_tracks`, дефолт `false`, наружу `StateFlow<Boolean>`; `MainActivity` передаёт его в `AppContainer` (`likedDownloadsEnabled`), там же создаётся `LikeDownloads` с провайдером `starred`.
- [x] Строка «Скачивать лайкнутые треки» первая в разделе «Загрузки»; «Только по Wi‑Fi» видна только при включённой.
- [x] Выключение показывает `settingsClearDownloadsDialogTitle/Body(count, size)`; «Удалить» → флаг `false`, затем `wipeAll()`; «Отмена» — галочка остаётся включённой.
- [x] Включение сразу ставит в очередь отсутствующие лайки (виден прогресс загрузки).
- [x] После обновления с прежней версии файлы не стираются, галочка в положении «выкл».
**Verify:** `client\gradlew.bat :app:compileDebugKotlin` → BUILD SUCCESSFUL; smoke на телефоне: лайк при выкл не появляется в «Скачанные», после включения — качается; выкл + «Удалить» → 0 треков.
**Depends on:** T1, T2
**Risk / rollback:** самый опасный срез (удаляет файлы) — проверять на устройстве с тестовой библиотекой; откат — сборка предыдущей версии.

### T4 — Десктоп: та же галочка

**Goal:** на ПК в настройках тот же переключатель с тем же поведением, независимо от телефона.
**Touch:** modify `client/desktop/src/main/kotlin/com/ozgen/navicloud/desktop/DesktopSettings.kt`,
`client/desktop/src/main/kotlin/com/ozgen/navicloud/desktop/Main.kt`.
**Done when:**
- [x] `DesktopPrefs.downloadLiked = false` + `downloadLikedFlow`; `Main.kt` передаёт его в `AppContainer`.
- [x] Строка в разделе «Загрузки» перед «Только по Wi‑Fi»; «Только по Wi‑Fi» видна только при включённой.
- [x] Выключение → тот же диалог, «Удалить» → флаг `false`, `wipeAll()`, папка загрузок пустеет (кроме файла, который играет, — он уходит после перезапуска).
- [x] Включение докачивает отсутствующие лайки.
**Verify:** `client\gradlew.bat :desktop:compileKotlin` → BUILD SUCCESSFUL; smoke: лайк при выкл не появляется в `S:\DMU\music`, при вкл — появляется; выкл → диалог → файлы удалены.
**Depends on:** T1, T2, T3 (ключи i18n и поле `AppContainer`)
**Risk / rollback:** Windows не удаляет открытый файл — проверено в T1; откат — предыдущая сборка.

### T5 — Меню трека без «Скачать»

**Goal:** при выключенной галочке пункта «Скачать» в меню трека нет ни на одной платформе; «Удалить скачивание» остаётся, если файл есть.
**Touch:** modify `client/sharedUi/src/commonMain/kotlin/com/ozgen/navicloud/ui/components/SongItem.kt`,
`client/sharedUi/src/commonMain/kotlin/com/ozgen/navicloud/ui/components/SongMenuHost.kt`.
**Done when:**
- [x] `SongMenuActions` получает `downloadsEnabled`, `SongMenuHost` собирает его из `AppContainer.likedDownloadsEnabled`.
- [x] При `false` пункт «Скачать» не отрисовывается; при `true` — как раньше.
- [x] Если файл уже есть (после обновления), «Удалить скачивание» показывается при любом положении галочки.
**Verify:** `client\gradlew.bat :sharedUi:compileKotlin` (или `:app:compileDebugKotlin`) → BUILD SUCCESSFUL; smoke на двух клиентах: меню трека при выкл без строки «Скачать», при вкл — со строкой.
**Depends on:** T3
**Risk / rollback:** меню используется и в оверфлоу плеера — проверить оба места; откат — вернуть пункт безусловным.

### T6 — Версия и полный прогон

**Goal:** изменения выходят одной сборкой, все тесты зелёные, число прогнанных тестов названо.
**Touch:** modify `client/gradle.properties` (`navicloudVersion=0.1.27-dmu`).
**Done when:**
- [x] `navicloudVersion` поднят; сборки Android и десктопа собираются.
- [x] `client\gradlew.bat :shared:test` зелёный, число тестов названо.
- [x] `pwsh -File scripts/test.ps1` зелёный (сервер не менялся — регресс не допускаем).
**Verify:** три команды выше → BUILD SUCCESSFUL / «all tests passed», тесты перечислены с количеством.
**Depends on:** T1–T5
**Risk / rollback:** релизные артефакты собираются отдельным скриптом (`scripts/build_desktop.ps1`, `build_apk.ps1`) — здесь только версия.

## Результаты (2026-12-08)

- `client\gradlew.bat :shared:test` — **39 тестов, 0 падений**, из них `LikeDownloadsTest` — 8.
- Тест умеет падать: инверсия гейта в `handleLiked` дала 2 красных, после отката снова зелёный.
- `client\gradlew.bat :desktop:compileKotlin` и `:app:compileDebugKotlin` — BUILD SUCCESSFUL.
- `pwsh -File scripts/test.ps1` — pytest **812 passed**, node **62 passed**, «all tests passed».
- Версия поднята до `0.1.27-dmu`; сборка артефактов (`build_desktop.ps1`, `build_apk.ps1`) не запускалась.
- Ручной smoke на живых устройствах остаётся за Demer'ом: галочка → лайк → файл; выкл → диалог → пусто.
