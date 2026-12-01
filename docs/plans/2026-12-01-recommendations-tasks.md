# Волна и рекомендации — задачи

Дизайн: [2026-12-01-recommendations-design.md](2026-12-01-recommendations-design.md).
Порядок — по зависимостям, не по файлам. Каждая задача оставляет проект рабочим.

---

### T1 — Миграция v8: таблицы рекомендаций и `plays.signal`

**Goal:** схема готова, старая база переезжает без потерь, существующие запросы не меняются.
**Touch:** `core/app/db.py` (SCHEMA_VERSION 7→8, `MIGRATIONS[8]`), `core/tests/test_migrations.py`.
**Done when:**
- [ ] таблицы `artist_links`, `artist_tags`, `dislikes`, `wave_sessions` создаются на пустой базе;
- [ ] колонка `plays.signal` добавлена, старые строки остаются с пустым значением;
- [ ] копия прод-базы (`data/dmu.db`) открывается, счётчики `plays`/`likes` до и после совпадают;
- [ ] `pytest core/tests/test_migrations.py` зелёный.
**Verify:** `.\.venv\Scripts\python.exe -m pytest core/tests/test_migrations.py -q` → all passed.
**Depends on:** —
**Risk / rollback:** неверный `ALTER TABLE` на живой базе. Откат — бэкап файла перед прогоном; миграция идёт в транзакции.

### T2 — Spike: хватает ли меток на моей музыке

**Goal:** ответить фактом, а не верой: у скольких из 20 реальных артистов из моих лайков находится MusicBrainz-запись и метки, и попадают ли они в нужного артиста.
**Touch:** разовый скрипт в `%TEMP%` (в репозиторий не попадает), запись результата в этот файл.
**Done when:**
- [ ] по 20 артистам (10 русских, 10 зарубежных) из моих лайков есть таблица: имя → найден / не найден → метки → правильно ли сопоставлено;
- [ ] в задаче записано число «найдено из 20» и два примера промаха, если они есть.
**Verify:** таблица в этом файле заполнена, скрипт удалён.
**Depends on:** —
**Risk / rollback:** если покрытие ниже 60%, проектировать «метки» как основной сигнал нельзя — вернуться в дизайн.

### T3 — Прослушивание получает честный сигнал

**Goal:** трек, вырубленный на пятой секунде, перестаёт быть прослушиванием; пауза на четыре часа не считается прослушиванием.
**Touch:** создать `core/app/listening.py`, изменить `core/app/routes/annotation.py`, тесты `core/tests/test_listening.py`.
**Done when:**
- [ ] «начал» открывает запись (`signal` пуст), «дослушал» закрывает её как `half` или `full`;
- [ ] следующий «начал» закрывает предыдущую запись: <30 с → `skip`, ≥30 с → `half`;
- [ ] запись старше четырёх часов закрывается как `none` при следующем обращении;
- [ ] повторный «дослушал» по уже закрытой записи не создаёт вторую строку;
- [ ] `pytest core/tests/test_listening.py core/tests/test_wave.py -q` зелёный.
**Verify:** `.\.venv\Scripts\python.exe -m pytest core/tests/test_listening.py -q` → all passed.
**Depends on:** T1
**Risk / rollback:** старые клиенты шлют только `submission=true` — такая запись должна закрываться сразу, без «начала».

### T4 — Профиль вкуса из действий (чистая функция)

**Goal:** на входе действия и метки, на выходе вес каждого артиста и каждой метки; затухание и повторяемость учтены.
**Touch:** создать `core/app/recommend.py`, тесты `core/tests/test_recommend_profile.py`.
**Done when:**
- [ ] дослушал до конца 2, половина 1.5, лайк 1, ранний скип −1, дизлайк −5;
- [ ] вес действия 60-дневной давности вдвое меньше свежего;
- [ ] десять прослушиваний одного артиста дают меньше, чем в десять раз больше одного;
- [ ] артист без меток всё равно получает вес (по себе), но не тянет метки;
- [ ] `pytest core/tests/test_recommend_profile.py -q` зелёный.
**Verify:** `.\.venv\Scripts\python.exe -m pytest core/tests/test_recommend_profile.py -q` → all passed.
**Depends on:** T1
**Risk / rollback:** веса — настройка, не архитектура: вынести в константы модуля.

### T5 — Оценка кандидатов и порядок волны (чистая функция)

**Goal:** из мешка кандидатов получается список, где 40% знакомого, 60% нового, не больше двух треков на артиста и нет двух подряд от одного исполнителя.
**Touch:** `core/app/recommend.py`, тесты `core/tests/test_recommend_order.py`.
**Done when:**
- [ ] при достатке кандидатов доля знакомых треков не выходит за 35–45% на первой десятке;
- [ ] третьего трека одного артиста в списке нет;
- [ ] два трека подряд от одного артиста не появляются;
- [ ] при нехватке «нового» список добирается знакомым, а не обрывается;
- [ ] `pytest core/tests/test_recommend_order.py -q` зелёный.
**Verify:** `.\.venv\Scripts\python.exe -m pytest core/tests/test_recommend_order.py -q` → all passed.
**Depends on:** T4
**Risk / rollback:** «знакомое» — артист из лайков или игранный за 90 дней; если правило окажется слишком строгим, вынести в константу.

### T6 — Сессия: якорь, штрафы, смена направления

**Goal:** скип в текущем вечере влияет на следующие треки, а пауза на ночь обнуляет сессию.
**Touch:** `core/app/recommend.py` (чистый переход состояния), `core/tests/test_recommend_session.py`.
**Done when:**
- [ ] сработавший трек становится якорем; скипнутый — никогда;
- [ ] второй ранний скип того же артиста выключает его до конца сессии;
- [ ] три ранних скипа подряд переводят волну на следующую группу вкуса;
- [ ] сессия старше четырёх часов не применяется;
- [ ] `pytest core/tests/test_recommend_session.py -q` зелёный.
**Verify:** `.\.venv\Scripts\python.exe -m pytest core/tests/test_recommend_session.py -q` → all passed.
**Depends on:** T3, T4
**Risk / rollback:** хранится в `wave_sessions` одной строкой JSON — сломали формат, чистим строку, волна работает без сессии.

### T7 — Дизлайк на сервере

**Goal:** трек, помеченный «не нравится», не возвращается в волне никогда, и это видно клиенту.
**Touch:** `core/app/routes/annotation.py` (`/rest/dislike`, `/rest/undislike`), `core/tests/test_dislike.py`.
**Done when:**
- [ ] `GET /rest/dislike?id=<track>` → `status: ok`, строка в `dislikes`;
- [ ] повторный вызов идемпотентен, `undislike` удаляет строку;
- [ ] волна не содержит дизлайкнутых треков и треков их артиста в текущей сессии;
- [ ] без авторизации — Subsonic-ошибка, а не 500;
- [ ] `pytest core/tests/test_dislike.py -q` зелёный.
**Verify:** `.\.venv\Scripts\python.exe -m pytest core/tests/test_dislike.py -q` → all passed.
**Depends on:** T3
**Risk / rollback:** перепутали `user_id` — чужой дизлайк скроет музыку. Тест на двух пользователях обязателен.

### T8 — Похожие артисты из ListenBrainz

**Goal:** по имени артиста сервер получает список похожих с оценками, кэширует и не падает, если сервис молчит.
**Touch:** создать `core/app/listenbrainz.py`, тесты `core/tests/test_listenbrainz.py`.
**Done when:**
- [ ] имя → идентификатор MusicBrainz через MusicBrainz, результат кэшируется в `artist_links` навсегда;
- [ ] похожие артисты кэшируются на сутки в `catalog_cache`;
- [ ] ответ ListenBrainz недоступен → возвращается пустой список, а не исключение;
- [ ] запросы к MusicBrainz идут не чаще одного в секунду;
- [ ] `pytest core/tests/test_listenbrainz.py -q` зелёный (HTTP подменён).
**Verify:** `.\.venv\Scripts\python.exe -m pytest core/tests/test_listenbrainz.py -q` → all passed.
**Depends on:** T1
**Risk / rollback:** неверное сопоставление имён. Ручная правка строки в `artist_links`; вредит только точности меток.

### T9 — Метки артистов догружаются фоном

**Goal:** у артистов постепенно появляются жанровые метки, и волна их использует, но никогда не ждёт.
**Touch:** `core/app/listenbrainz.py`, `core/app/main.py` (фоновая задача), `core/tests/test_tags.py`.
**Done when:**
- [ ] метки пишутся в `artist_tags`, повторно не запрашиваются;
- [ ] фоновая задача берёт не более одного артиста в секунду и не блокирует запросы;
- [ ] волна, запрошенная при пустых метках, отдаёт результат (деградация, не ошибка);
- [ ] `pytest core/tests/test_tags.py -q` зелёный.
**Verify:** `.\.venv\Scripts\python.exe -m pytest core/tests/test_tags.py -q` → all passed.
**Depends on:** T8
**Risk / rollback:** фоновый цикл съест ядро. Лимит частоты и потолок «сколько артистов за прогон»; выключить одной константой.

### T10 — Волна собирается на новых источниках

**Goal:** `/rest/wave` отдаёт волну из профиля, сессии и ListenBrainz, с откатом на Deezer и объяснением в ответе.
**Touch:** `core/app/wave.py`, `core/app/routes/browsing.py`, `core/tests/test_wave.py`.
**Done when:**
- [ ] скипнутый трек больше не становится семенем (тест: лайк → скип → волна не от этого артиста);
- [ ] волна не содержит лайкнутого, недавно игранного и дизлайкнутого;
- [ ] ListenBrainz недоступен → волна собирается на Deezer-похожих, ответ 200;
- [ ] Deezer недоступен → Subsonic-ошибка, а не пустой список (поведение сохраняется);
- [ ] в ответе есть `seed.mode`, `seed.artists`, `seed.tags`;
- [ ] `pytest core/tests/test_wave.py -q` зелёный, старые тесты не переписаны под новый код.
**Verify:** `.\.venv\Scripts\python.exe -m pytest core/tests/test_wave.py -q` → all passed.
**Depends on:** T2, T5, T6, T7, T8, T9
**Risk / rollback:** самая большая задача. Если не влезает в сессию — резать на «кандидаты и оценка» / «метки и объяснение». Откат — вернуть прежний `wave.py`.

### T11 — Android: кнопка «не нравится» в плеере

**Goal:** в плеере рядом с лайком есть кнопка, нажатие убирает трек из волны навсегда, повторное — возвращает.
**Touch:** `client/.../ui/player/`, `client/.../data/MusicRepository.kt`, `client/.../core/network/SubsonicApi.kt`.
**Done when:**
- [ ] кнопка видна в плеере и показывает состояние трека;
- [ ] нажатие вызывает `/rest/dislike`, повторное — `/rest/undislike`;
- [ ] после перезапуска приложения состояние сохраняется (сервер — источник правды);
- [ ] офлайн-нажатие не теряется и уходит при появлении сети.
**Verify:** `client\gradlew.bat :shared:test` → BUILD SUCCESSFUL; вручную: дизлайк → трек не приходит в волне.
**Depends on:** T7
**Risk / rollback:** ломает очередь, если состояние не приходит с сервера. Откат — убрать кнопку, сервер остаётся.

### T12 — Android: объяснение волны

**Goal:** под волной видно, из чего она собрана: режим и метки.
**Touch:** `client/.../ui/screens/` (экран волны), `client/.../data/MusicRepository.kt`.
**Done when:**
- [ ] при `seed.mode = history` видно строку с метками («русский рок, пост-панк»);
- [ ] при `mode = chart` видно, что истории пока мало;
- [ ] пустые метки не рисуют пустую строку;
- [ ] старый сервер без `seed.tags` не ломает экран.
**Verify:** `client\gradlew.bat :shared:test` → BUILD SUCCESSFUL; вручную: открыть волну, увидеть строку.
**Depends on:** T10
**Risk / rollback:** только тексты, откат — скрыть строку.

### T13 — Полный прогон и выкатка

**Goal:** весь набор зелёный, волна работает на проде, старое поведение не сломано.
**Touch:** без правок кода, только проверка и деплой.
**Done when:**
- [ ] `pwsh -File scripts/test.ps1` → все тесты зелёные, число названо;
- [ ] `client\gradlew.bat :shared:test` → BUILD SUCCESSFUL;
- [ ] на проде `/rest/wave?count=5` отдаёт 200 и непустой список, память `dmu-core` в пределах лимита;
- [ ] в логах нет ошибок ListenBrainz/MusicBrainz за час после выкатки.
**Verify:** `pwsh -File scripts/test.ps1` → `all tests passed`.
**Depends on:** T1–T12
**Risk / rollback:** деплой ломает прод. Бэкап `app.bak-<дата>`, откат одним `scp` + рестарт.
