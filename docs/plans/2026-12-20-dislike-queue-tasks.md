# Дизлайк в клиенте: убрать из очереди, не повторять в шафле — tasks

Дизайн: [2026-12-20-dislike-queue-design.md](2026-12-20-dislike-queue-design.md).

### T1 — Чистые правила очереди: фильтр восстановления и круговой шафл

**Goal:** в shared есть проверяемые функции, которые убирают дизлайкнутое из сохранённой очереди и строят шафл без повторов.
**Touch:** создать `client/shared/src/main/kotlin/com/ozgen/navicloud/playback/QueueFilters.kt`, тесты `client/shared/src/test/kotlin/com/ozgen/navicloud/playback/QueueFiltersTest.kt`.
**Done when:**
- [ ] `filterRestoredQueue` удаляет все копии дизлайкнутых, пересчитывает индекс и позицию, возвращает `null` для пустого результата.
- [ ] `ShuffleCycle` не повторяет uid до конца круга, сбрасывает круг, исключает текущий uid, переживает удаление/добавление uid.
- [ ] `QueueFiltersTest` зелёный: `client\gradlew.bat :shared:test --tests "*QueueFiltersTest"`.
**Verify:** `cd client && .\gradlew.bat :shared:test --tests "*QueueFiltersTest"` → BUILD SUCCESSFUL, все тесты пройдены.
**Depends on:** —
**Risk / rollback:** новый файл, ничего не подключено; откат — удалить файл и тест.

### T2 — Буфер волны умеет забывать дизлайкнутые id

**Goal:** `WaveQueuePolicy` может выкинуть из буфера конкретные треки, не ломая остальную предзагрузку.
**Touch:** изменить `client/shared/src/main/kotlin/com/ozgen/navicloud/playback/WaveQueuePolicy.kt`; тесты `WaveQueuePolicyTest.kt`.
**Done when:**
- [ ] `purge(blockedIds)` удаляет совпавшие треки, остальные остаются; пустой буфер после purge даёт `hasBuffer() == false`.
- [ ] существующие тесты `WaveQueuePolicyTest` зелёные.
**Verify:** `cd client && .\gradlew.bat :shared:test --tests "*WaveQueuePolicyTest"` → BUILD SUCCESSFUL.
**Depends on:** —
**Risk / rollback:** метод изолирован; откат — убрать метод и тесты.

### T3 — Дизлайк удаляет трек из очереди на десктопе, Android и пульте

**Goal:** при дизлайке все копии трека исчезают из активной очереди; если играл он — сразу стартует следующий, двойного скипа нет.
**Touch:** `client/shared/.../playback/PlayerApi.kt`, `PlayerPorts.kt`, `MusicRepository.kt` (`dislikedIds`), `NowPlayingScreen.kt`, `MpvPlayerController.kt`, `Media3PlayerController` (`client/app/.../PlayerController.kt`), `ActivePlayerController.kt`, `RemotePlayerController.kt`; тест `client/desktop/src/test/kotlin/com/ozgen/navicloud/desktop/DislikePlaybackTest.kt`.
**Done when:**
- [ ] `PlayerController.excludeSong(songId)` объявлен и реализован во всех реализациях; `NowPlayingViewModel.toggleDislike` при включении запрета вызывает его вместо `skipNext()`.
- [ ] на десктопе дизлайк текущего удаляет все копии и запускает ровно следующий трек; дизлайк не текущего не меняет воспроизведение.
- [ ] десктопные тесты `DislikePlaybackTest` зелёные.
**Verify:** `cd client && .\gradlew.bat :shared:test :desktop:test --tests "*DislikePlaybackTest"` → BUILD SUCCESSFUL.
**Depends on:** T1, T2
**Risk / rollback:** меняется интерфейс `PlayerController`; компиляция обоих клиентов обязательна; откат — вернуть `skipNext()` в VM и удалить метод.

### T4 — Восстановленная очередь не возвращает дизлайкнутые треки

**Goal:** после перезапуска приложения сохранённая очередь приходит без запрещённых треков и с корректным текущим индексом.
**Touch:** `client/shared/src/main/kotlin/com/ozgen/navicloud/playback/QueueCore.kt`; тест в `FavoritesContinuationTest.kt` или отдельный `QueueRestoreTest.kt` (с кэшем `DislikeState`).
**Done when:**
- [ ] `QueueCore.restore` фильтрует `RestoredQueue` через `filterRestoredQueue` по `music.dislikedIds()`.
- [ ] если всё удалено — хранилище очищено и возвращается `null`.
- [ ] тест восстановления зелёный: `:shared:test --tests "*QueueRestore*"`.
**Verify:** `cd client && .\gradlew.bat :shared:test --tests "*QueueRestore*"` → BUILD SUCCESSFUL.
**Depends on:** T1, T3 (метод `dislikedIds`)
**Risk / rollback:** формат `queue.json` не меняется; откат — вернуть `restore()` без фильтра.

### T5 — Предзагрузка волны не возвращает дизлайкнутое и после дизлайка

**Goal:** если трек дизлайкнули, пока он лежал в буфере или летел в ответе, он не попадёт в очередь.
**Touch:** `MpvPlayerController.kt`, `Media3PlayerController` (`PlayerController.kt`), `WaveQueuePolicy.kt` (использование `purge`); тесты `DislikePlaybackTest.kt`/`WaveQueuePolicyTest.kt`.
**Done when:**
- [ ] `ensureWavePrefetch`/append фильтруют входящий кусок и буфер по локальным `dislikedIds()` + сессионному набору исключённых.
- [ ] `excludeSong` чистит буфер через `wavePolicy.purge(setOf(songId))`.
- [ ] тест: буфер с дизлайкнутым id не доклеивается; после `excludeSong` дизлайкнутый не появляется в очереди.
**Verify:** `cd client && .\gradlew.bat :shared:test :desktop:test` → BUILD SUCCESSFUL.
**Depends on:** T3, T4
**Risk / rollback:** гонка с in-flight ответом; фильтр на доклейке закрывает её; откат — убрать фильтр/purge.

### T6 — Шафл десктопа идёт кругами без повторов

**Goal:** в shuffle на десктопе каждый трек очереди играет один раз за круг; дизлайкнутый исчезает из круга вместе с удалением из очереди.
**Touch:** `MpvPlayerController.kt` (`advance`, `nextIndexAfterFailure`, `playAt`, `toggleShuffle`, `play`); тест в `DislikePlaybackTest.kt` или `ShufflePlaybackTest.kt`.
**Done when:**
- [ ] при shuffle N вызовов «следующий» на N треках дают N разных uid; после исчерпания круг начинается заново.
- [ ] ручной выбор/старт трека учитывается как сыгранный в текущем круге.
- [ ] тест шафла зелёный.
**Verify:** `cd client && .\gradlew.bat :desktop:test --tests "*Shuffle*"` → BUILD SUCCESSFUL.
**Depends on:** T1
**Risk / rollback:** shuffle — только десктоп (Android на Media3 DefaultShuffleOrder); откат — вернуть случайный выбор.

### T7 — Полный прогон и сборка клиентов

**Goal:** весь набор тестов и обе сборки зелёные, ручной smoke подтверждает поведение.
**Touch:** без новых файлов, только прогон/сборка при необходимости правки.
**Done when:**
- [ ] `cd client && .\gradlew.bat :shared:test :desktop:test :desktop:compileKotlin :app:compileDebugKotlin` → BUILD SUCCESSFUL.
- [ ] `pwsh -File scripts/test.ps1` (из `02_Projects/Dmu`) → all tests passed.
- [ ] ручной smoke на десктопе: волна+shuffle, дизлайк играющего → трек исчез из очереди и заиграл следующий; дизлайк из очереди → пропал; рестарт → не восстановлен.
**Verify:** команды выше → exit code 0 и описанный smoke.
**Depends on:** T1–T6
**Risk / rollback:** Android-сборка может вскрыть расхождение сигнатур; править в рамках T3/T5 до зелёного.
