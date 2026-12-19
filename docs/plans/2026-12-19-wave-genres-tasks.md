# Волна от жанров — задачи

Дизайн: [2026-12-19-wave-genres-design.md](2026-12-19-wave-genres-design.md).
Порядок — сверху вниз, каждый шаг коммитится отдельно и не ломает сборку.

Полный прогон сервера: `pwsh -File scripts/test.ps1` (из корня Dmu).
Клиент: `client\gradlew.bat :shared:test --console=plain`.
Компиляция клиента: `client\gradlew.bat :app:compileDebugKotlin :desktop:compileKotlin --console=plain`.

---

### T1 — Жанровая таксономия и кэш жанров артиста

**Goal:** сервер умеет по bare Deezer id артиста отдать его жанровые листья и
зонтики из кэша `artist_genres`, с Deezer-альбомами как основным источником
и MusicBrainz `inc=genres` как fallback.

**Touch:** создать `core/app/genres.py`, `core/tests/test_genres.py`,
`core/tests/test_migration_v11.py`; изменить `core/app/db.py`
(`SCHEMA_VERSION = 11`, таблица `artist_genres`, шаг миграции),
`core/app/listenbrainz.py` (запрос `inc=genres` и разбор).

**Done when:**
- [ ] Справочник содержит 30 согласованных листьев и 9 зонтиков; `normalize`
  раскладывает `russian rock` → Rock, `хип-хоп` → Hip-Hop/Rap, широкие
  Deezer-жанры (`Rock`, `Electronic`/`Dance`, `Pop`, `Rap/Hip Hop`) → только
  зонтик, а `Films/Games`, `Kids`, региональные корзины и мусорные теги → пусто.
- [ ] `artist_genres(db_path, artist_id, name)` берёт жанры до 5 альбомов
  Deezer, кэширует результат в `artist_genres`; повторный вызов не ходит в
  сеть. Пустой Deezer → MusicBrainz `inc=genres`; оба пусты → `[]` с
  коротким TTL; ошибка Deezer не роняет вызов.
- [ ] MusicBrainz не блокирует запрос: если его кэш пуст, используется
  нормализованный `artist_tags`, а догрузка ставится фоном.
- [ ] `test_genres.py` и `test_migration_v11.py` зелёные: миграция v10→v11
  создаёт таблицу, повтор идемпотентен, схема свежей и мигрированной базы
  совпадает.

**Verify:** `.venv\Scripts\python.exe -m pytest core\tests\test_genres.py core\tests\test_migration_v11.py -q` → все тесты зелёные, exit code 0.

**Depends on:** —

**Risk / rollback:** холодный резолв делает несколько запросов альбомов;
ошибки Deezer/MB не должны ронять волну. Откат — убрать модуль и миграцию
v11, таблица кэша без данных пользователя.

---

### T2 — Чистый планировщик состава `mix.py`

**Goal:** чистая функция собирает из аннотированных кандидатов список с
квотами 80/20, 5% избранного, ≤50% знакомых в ядре, ≤2 трека с артиста и без
соседей одного артиста, и сообщает, каких кандидатов не хватает для досбора.

**Touch:** создать `core/app/mix.py`, `core/tests/test_mix.py`.

**Done when:**
- [ ] Для `limit=50`: ядро 40 (3 избранного, среди остальных 37 знакомые
  ≤18 и новые ≥19), исследование 10; для `limit=30`: ядро 24 (2 избранного,
  внутри 22 знакомые ≤11), исследование 6 — при достаточном пуле.
- [ ] Знакомые кончились → остаток ядра добивается только новыми; новых не
  хватает → результат возвращает дефицит `new`/`core` (для расширения пула),
  а не тихо укорачивает список; чужими жанрами ядро не добивается никогда.
- [ ] Корзины избранного, исследования и «знакомые/новые» перемешаны по
  списку, а не идут блоками; ни один артист не идёт дважды подряд и не чаще
  2 раз; дубли по id и `track_key` отсекаются; пустой профиль → результат
  пустой с признаком «нужен чарт-онбординг».
- [ ] `test_mix.py` зелёный.

**Verify:** `.venv\Scripts\python.exe -m pytest core\tests\test_mix.py -q` → все тесты зелёные, exit code 0.

**Depends on:** —

**Risk / rollback:** ошибка в квотах — тихая; поэтому все границы (50/30,
пустые пулы, ровно половина) покрыты тестами. Откат — модуль не подключён
до T3, удаляется без следа.

---

### T3 — Сервер: персональная волна от жанров

**Goal:** `GET /rest/wave?count=50` и `/api/wave` без сида собирают личную
волну по жанровому пулу (не от трёх артистов-семян), применяют `mix`,
умеют `exclude` и возвращают совместимый ответ с жанровым объяснением.

**Touch:** изменить `core/app/wave.py`,
`core/app/routes/browsing.py`, `core/app/routes/api.py`,
`core/tests/test_wave*.py`; создать `core/tests/test_wave_genres.py`.

**Done when:**
- [ ] Пул собирается по зонтикам ядра: жанровые чарты Deezer, топы
  представителей жанров, похожие на моих артисты с фильтром по зонтику,
  свежие релизы любимых, избранное из БД; отдельно — исследование: соседние
  жанры, глобальный чарт и старые хиты (альбом старше 3 лет, популярные по
  `rank`).
- [ ] История: знакомый артист = лайк или дослушивание за 7 дней; избранное
  = лайк без проигрывания 30 дней; исключения — лайкнутое (кроме корзины
  избранного), игранное за 14 дней, дизлайки, заглушки, `exclude` из запроса.
- [ ] 80/20, 5%, ≤50% знакомых, лимит артиста соблюдены на ответе;
  `exclude=tr_1,tr_2` убирает эти треки; при нехватке новых пул расширяется
  и ответ всё равно содержит 50 при достаточном каталоге; чужие жанры не
  превышают 20%; холодный профиль отдаёт `mode: "chart"`.
- [ ] Ответ `/rest/wave` и `/api/wave` обратно совместим: `wave.song`,
  `wave.seed.mode == "history"` (чарт — `"chart"`), `seed.tags` = зонтики
  ядра; `persist_tracks` вызывается до отдачи; `seed=<artist>` и
  `getSimilarSongs2` остаются явным радио артиста и не сломаны.
- [ ] `test_wave*.py` и `test_wave_genres.py` зелёные.

**Verify:** `.venv\Scripts\python.exe -m pytest core\tests\test_wave.py core\tests\test_wave_recommend.py core\tests\test_wave_extras.py core\tests\test_wave_genres.py -q` → все зелёные, exit code 0.

**Depends on:** T1, T2

**Risk / rollback:** дополнительная нагрузка на Deezer при холодном кэше и
неверная классификация жанров; ошибки каталога остаются `CatalogError`, а не
пустым списком. Откат — вернуть прежний `wave.py`/маршруты; `mix.py` и
`artist_genres` остаются неиспользуемыми.

---

### T4 — Сервер: «Волна по треку» (`seed_track`)

**Goal:** `GET /rest/wave?seed_track=tr_<id>&count=50` (и `/api/wave`)
запускает явный режим вокруг трека/артиста: `mode: "track"`, без квот 80/20,
продолжение тем же `seed_track` без дрейфа.

**Touch:** изменить `core/app/wave.py`, `core/app/routes/browsing.py`,
`core/app/routes/api.py`; создать `core/tests/test_wave_by_track.py`.

**Done when:**
- [ ] `seed_track` принимает `tr_123` и `123`; трек берётся из БД или Deezer
  `/track/{id}`, сидом становится его артист; неизвестный id — ошибка
  Subsonic 70, а не пустой список.
- [ ] Ответ содержит `mode: "track"`, сам seed-трек не попадает в список;
  квоты 80/20/избранного не применяются; `exclude` работает; повторный
  запрос с тем же `seed_track` остаётся в том же жанровом районе, а не
  уползает за играющим артистом.
- [ ] `test_wave_by_track.py` зелёный; тесты `seed=<artist>` по-прежнему
  зелёные.

**Verify:** `.venv\Scripts\python.exe -m pytest core\tests\test_wave_by_track.py core\tests\test_wave.py -q` → все зелёные, exit code 0.

**Depends on:** T3

**Risk / rollback:** путаница между `seed` и `seed_track`; явные режимы
изолированы от `mix`. Откат — убрать параметр и ветку `seed_track`.

---

### T5 — Клиент: контракт API волны (50, `seedTrack`, `exclude`, без кэша)

**Goal:** `MusicRepository` умеет запросить свежий кусок волны на 50
треков — персональный или по треку — с `exclude` и без записи в дневной
кэш `foryou:wave`.

**Touch:** изменить `client/shared/src/main/kotlin/com/ozgen/navicloud/core/network/SubsonicApi.kt`,
`.../core/network/dto/SubsonicDtos.kt`, `.../data/MusicRepository.kt`;
создать тест `client/shared/src/test/kotlin/com/ozgen/navicloud/data/WaveChunkTest.kt`
(или в существующем тестовом стиле репозитория).

**Done when:**
- [ ] `SubsonicApi.getWave` принимает `count = 50`, `seed`, `seedTrack`,
  `exclude` (id через запятую); дефолтный размер волны — 50.
- [ ] Новый вызов куска (`waveChunk`) всегда ходит в сеть, не читает и не
  пишет `foryou:wave`, передаёт `seedTrack` и `exclude`; при пустом/старом
  ответе деградирует безопасно (пустой список, без падения).
- [ ] Первичная загрузка экрана волны сохраняет дневной кэш и теперь просит
  50; старые вызовы `wave()` компилируются.
- [ ] `:shared:test` зелёный, новые тесты называют число проверенных
  случаев.

**Verify:** `client\gradlew.bat :shared:test --console=plain` → BUILD SUCCESSFUL, все тесты (включая `WaveChunkTest`) зелёные.

**Depends on:** T4

**Risk / rollback:** неверный query-параметр молча даст пустую волну; тесты
фиксируют имена и значения параметров. Откат — вернуть старые сигнатуры
Retrofit, UI ещё не завязан.

---

### T6 — Клиент: правила контекста волны и предзагрузки

**Goal:** общие чистые правила в `shared` знают, что личная волна и «волна
по треку» сохраняют свой контекст при дозаправке, а `WaveQueuePolicy` ведёт
буфер следующего куска: предзагрузка, подклейка, гонки поколений, ошибки,
офлайн, дедуп и окно `exclude`.

**Touch:** изменить `client/shared/src/main/kotlin/com/ozgen/navicloud/playback/PlayerApi.kt`
(`PlaybackContext.Wave`: `seedArtistId`, новый `seedTrackId = null`),
`.../playback/PlaybackRules.kt`; создать
`.../playback/WaveQueuePolicy.kt`; тесты
`client/shared/src/test/kotlin/com/ozgen/navicloud/playback/WaveQueuePolicyTest.kt`
и обновить `PlaybackRulesTest.kt`; проверить `desktop/.../PlaybackContinuityTest.kt`.

**Done when:**
- [ ] `continuationFor` для `Wave` возвращает тот же контекст (`seedArtistId`
  и/или `seedTrackId`), а не артиста играющего трека; `endlessAfterPlay` для
  волны по-прежнему включает endless.
- [ ] `WaveQueuePolicy` на фейковом загрузчике: предзагрузка стартует сразу
  после получения активного куска; буфер подклеивается у конца (≤3 трека);
  поздний ответ старого поколения выбрасывается; ошибка не роняет плеер и
  повторяется; офлайн не ходит в сеть; дубли по id отсекаются; `exclude`
  собирается из окна последних 200 id очереди.
- [ ] Тесты правил и политики зелёные; Android/desktop компилируются.

**Verify:** `client\gradlew.bat :shared:test --console=plain` → BUILD SUCCESSFUL; `client\gradlew.bat :desktop:compileKotlin :app:compileDebugKotlin --console=plain` → BUILD SUCCESSFUL.

**Depends on:** T5

**Risk / rollback:** гонки предзагрузки — главный источник дублей/зависаний;
поэтому логика живёт в чистом классе и проверяется с подменённым
загрузчиком. Откат — старый `PlaybackContext`-контракт; контроллеры ещё не
переключены до T7.

---

### T7 — Клиент: бесконечная личная волна по 50 с предзагрузкой

**Goal:** на Android и desktop личная волна стартует куском из 50 и сразу
в фоне готовит следующие 50, подклеивая их без паузы и без повторов; старый
сид от играющего артиста больше не отправляется.

**Touch:** изменить
`client/app/src/main/java/com/ozgen/navicloud/playback/PlayerController.kt`,
`client/desktop/src/main/kotlin/com/ozgen/navicloud/desktop/MpvPlayerController.kt`,
`client/shared/src/main/kotlin/com/ozgen/navicloud/playback/QueueCore.kt`,
`client/shared/src/main/kotlin/com/ozgen/navicloud/playback/PlayerPorts.kt`,
`client/sharedUi/src/commonMain/kotlin/com/ozgen/navicloud/ui/screens/wave/WaveScreen.kt`;
обновить тесты `shared`/`desktop`, где зашит старый контекст.

**Done when:**
- [ ] Старт личной волны просит 50; сразу после получения активного куска
  уходит фоновый запрос следующего 50 без `seed` и с `exclude` окна очереди;
  у конца активного куска следующий буфер подклеивается, затем сразу
  запрашивается очередной.
- [ ] Дублей id в очереди нет; при ошибке фонового запроса очередь
  продолжает играть, запрос повторяется у конца; офлайн-режим не ходит в
  сеть и играет только скачанное; ручной refresh/смена контекста/стоп
  сбрасывают буфер и не дают позднему ответу попасть в новую очередь.
- [ ] Старый путь `seed = текущий артист` удалён из контроллеров и
  `QueueCore`; `PlaybackContext.Wave()` продолжается как персональная
  волна, `PlaybackContext.Wave(seedTrackId=...)` — как волна по треку.
- [ ] Компиляция Android/desktop и `:shared:test` зелёные; ручной smoke на
  десктопе и телефоне: волна из 50, в логах/сети виден запрос следующего
  куска до конца первого, переход на 50-й+ трек идёт без паузы, id не
  повторяются.

**Verify:** `client\gradlew.bat :shared:test :app:compileDebugKotlin :desktop:compileKotlin --console=plain` → BUILD SUCCESSFUL; ручной smoke по пункту выше.

**Depends on:** T6

**Risk / rollback:** очередь может вырасти и в ней остаются сыгранные треки;
гонки закрываются поколением из T6. Откат — вернуть прежнюю дозаправку
`seed`-ом и старый `QueueCore`.

---

### T8 — Клиент: «Волна по треку» в меню

**Goal:** в меню любого трека (список, плеер, очередь) есть пункт «Волна по
треку»: он грузит `/rest/wave?seed_track=<id>&count=50` и запускает
плеер с контекстом `Wave(seedTrackId=...)`; дальнейшие куски остаются
вокруг этого трека.

**Touch:** изменить
`client/sharedUi/src/commonMain/kotlin/com/ozgen/navicloud/ui/components/SongItem.kt`
(`SongMenuActions`, `SongContextMenuItems`),
`.../ui/components/SongMenuHost.kt`,
`client/shared/src/main/i18n/{ru,en,tr,de}.json`, `keys.json`;
при необходимости добавить чистую проверку/тест в `shared`.

**Done when:**
- [ ] В `SongContextMenuItems` появился пункт «Волна по треку»; нажатие
  показывает загрузку/тост при ошибке, при успехе запускает воспроизведение
  с `PlaybackContext.Wave(seedTrackId = song.id)` и `contextLabel` с
  названием трека; для неизвестного id сервера показывается понятная
  ошибка, а не тишина.
- [ ] Следующий кусок волны по треку запрашивается с тем же `seedTrack` и
  `exclude`, а не как персональная волна.
- [ ] Все i18n-файлы и `keys.json` согласованы (тест ключей проекта зелёный);
  Android/desktop компилируются.
- [ ] Ручной smoke Android/desktop: меню трека в поиске/лайках → «Волна по
  треку» → играют похожие треки, 50-й+ трек продолжается без паузы, пункт
  не ломает обычные действия меню.

**Verify:** `client\gradlew.bat :shared:test :app:compileDebugKotlin :desktop:compileKotlin --console=plain` → BUILD SUCCESSFUL; ручной smoke по пункту выше.

**Depends on:** T4 (серверный `seed_track`), T7 (клиентская предзагрузка)

**Risk / rollback:** пункт меню дублируется в плеере через общий
`SongContextMenuItems` — проверить оба места. Откат — убрать пункт и
`Wave(seedTrackId=...)`, серверный параметр остаётся совместимым.

---

### T9 — Полный прогон и фиксация решения

**Goal:** весь набор тестов проекта зелёный одной командой, решение о
жанровой волне записано в `decisions.md`, ручная приёмка пройдена, число
прогнанных тестов названо.

**Touch:** изменить `decisions.md` (решение о волне от жанров, рядом с
решением 12), при необходимости `HANDOFF.md`/`STATUS.md`.

**Done when:**
- [ ] `pwsh -File scripts/test.ps1` зелёный, названо число pytest и node
  тестов.
- [ ] `client\gradlew.bat :shared:test :app:compileDebugKotlin :desktop:compileKotlin --console=plain`
  зелёный.
- [ ] Ручная приёмка на десктопе и телефоне: волна 50 без повторов и без
  пауз при переходе на следующий кусок; на 10-часовой сессии куски остаются
  в жанровом ядре; доля чужих жанров ≤20%; знакомые ≤половины ядра, при их
  нехватке идут только незнакомые; избранное всплывает парой треков;
  «Волна по треку» запускается и не уползает; старый `seed=<артист>`
  по-прежнему работает как радио артиста.
- [ ] В `decisions.md` записано решение и ссылки на дизайн/задачи.

**Verify:** `pwsh -File scripts/test.ps1` → `all tests passed`; `client\gradlew.bat :shared:test :app:compileDebugKotlin :desktop:compileKotlin --console=plain` → BUILD SUCCESSFUL; ручная приёмка по пункту выше.

**Depends on:** T1–T8

**Risk / rollback:** если ручная приёмка показала перекос (например,
слишком мало новых артистов или волна уползает), не закрывать задачу, а
вернуться в дизайн и поправить квоты/пул отдельным шагом.
