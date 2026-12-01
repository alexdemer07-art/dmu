# Dmu v2 — технические задачи

Живой чеклист. Статусы: `[ ]` todo · `[~]` в работе · `[x]` готово · `[!]` нужен Demer.
Дизайн — [2026-12-01-dmu-v2-device-architecture-design.md](docs/plans/2026-12-01-dmu-v2-device-architecture-design.md)
(на пункт «Subsonic вырезаем» **устарел** — см. ниже, обновим позже).

Обновлено: 2026-12-01.

**Курс:** сначала мобильный клиент (Android). ПК (Windows) отложен — общий код есть, но
сборку и полировку делаем после мобилки. Пометка «mobile» — где работа идёт по телефону.

## База клиента: NaviCloud

- **NaviCloud** (`akinozgen/navicloud`, GPL-3.0, Kotlin Multiplatform), клон в `02_Projects/Dmu/client`:
  - `:shared` — общая логика: Subsonic-клиент, репозитории, очередь, `ForYouMixer`, скачивание/офлайн.
  - `:sharedUi` — Compose UI, разделён на commonMain/androidMain/desktopMain → разные представления.
  - `:desktop` — Windows (libmpv/JNA, трей, SMTC).
- Проверено: Android `:app:assembleDebug` — **BUILD SUCCESSFUL** (APK 74.9 МБ);
  `:desktop:compileKotlin` — **BUILD SUCCESSFUL**. Полная Windows-упаковка требует JDK 21 + `libmpv-2.dll`.
- **Решение: Subsonic остаётся** (сервер уже его отдаёт; клиенты с офлайном — готовые).
  Обратимый пароль (`subsonic_password_enc`) возвращается как цена протокола.

## Фаза A. Сервер (`core/`)

- [x] **A1. `GET /api/source/{track_id}`** — прямая ссылка HitMo без байтов через сервер.
- [x] **A2. YouTube в `/api/source`** — маркер `resolve: "client"`.
- [x] **A3. `POST /api/auth/token`** — device-токен (на будущее; NaviCloud ходит по `u`+`t+s`).
- [x] **A4. `/api/stream/{id}`** — резервный прокси (оставлен).
- [x] **A5. Тесты** — полный `scripts/test.ps1` зелёный.

## Фаза B. Клиент (NaviCloud)

- [x] **B1. Клон NaviCloud + baseline-сборка** (Android APK + desktop compile).
- [~] **B2. Подключить к нашему серверу**: вход, каталог, стрим — работают на проде.
  Поиск по трекам починен: `/rest/search3` ходит в живой Deezer (коммит `35be0de`, задеплоено).
- [x] **B3. Офлайн «лайк → скачивание»** *(mobile)*: лайк → через 2 с качается; снятие лайка →
  отмена загрузки и удаление файла; снятие во время скачивания → прекращение. Плюс **сверка при
  запуске**: клиент тянет starred с сервера и докачивает недостающее (коммиты `e43e5f3`, `53f46e4`).
- [ ] **B4. Волна в клиенте — ОТДЕЛЬНАЯ СЕССИЯ.** Scope: показать наш `/api/wave` как
  radio/similar в NaviCloud. Сервер: `/api/wave` и `getSimilarSongs2` уже есть — отдать волну в
  Subsonic-форме (например `/rest/wave.view` со `song[]`). Клиент: `MusicRepository`,
  `ForYouMixer`, домашний экран. Первым делом — выяснить, что уже дергает home NaviCloud.
- [x] **B5. Брендинг и русский язык** *(mobile)*: приложение называется **DMU** (`app_name`,
  `AppInfo.NAME`), добавлен **русский** (`ru.json`, `RuStrings`, `AppLanguage.RUSSIAN`, выбор языка
  в настройках), версия **0.1.0-dmu** видна в «Настройки → О приложении» (`AppInfo.VERSION`).
  Клиентский коммит `49843a9`. Осталось: собственная иконка (см. B8) и правки экранов по вкусу.
- [x] **B8. Иконка приложения**: взяли готовую картинку Demer (оранжевый призрак в наушниках).
  `scripts/make_adaptive_icon.py` режет по альфе и вписывает в safe-zone 66% (432px);
  adaptive = foreground PNG + градиентный фон (`#FFF8EF→#FFE1C0`). Генерацию пайплайном — на потом.
- [~] **B6. Windows-сборка — отложено**: JDK 21 + `libmpv-2.dll` → runnable installer.
  Общий код компилируется (`:desktop:compileKotlin` зелёный), собираем после мобилки.
- [x] **B7. Яндекс-импорт лайков**: сделано **без токена** — забрали лайки из авторизованной веб-сессии
  (`api.music.yandex.ru`, куки). 321 строка → 288 найдено в Deezer → +288 лайков (стало 293).
  Скрипт `scripts/import_yandex_likes.py` (резолв в Deezer, лайки без очереди на скачивание).
  Со включённой сверкой при запуске (B3) импортированные лайки докачиваются при старте клиента.

## Фаза C. Воспроизведение и офлайн (проверка)

- [ ] **C1.** Стрим трека с сервера (Subsonic `/rest/stream`).
- [ ] **C2.** HitMo напрямую (302), YouTube через прокси.
- [ ] **C3.** Лайк → скачано → офлайн-игра с устройства.
- [ ] **C4.** Сервер выключен → любимое играет с диска.
- [ ] **C5.** Приёмка руками на телефоне (ПК отложен).

## Фаза D. Документация (позже — сейчас не трогаем)

- [ ] **D1.** Переписать `STATUS.md`, `plan.md`, `decisions.md` под v2 (Subsonic + NaviCloud).
- [ ] **D2.** `tempus-contract.md` → заменить на актуальный Subsonic-контракт.
- [ ] **D3.** `android/README.md` → под NaviCloud.
- [ ] **D4.** Обновить `HANDOFF.md`.

## Фаза E. Серверные доработки под Subsonic-клиент

- [ ] **E0.** `/rest/stream` и `/rest/download`: для HitMo — **302** на прямую ссылку (клиент качает
  напрямую), для YouTube — прокси.
- [ ] **E1.** Волна в Subsonic — отдельная сессия (вместе с B4): `getSimilarSongs2`/radio или
  `/rest/wave.view`, чтобы NaviCloud показывал «для тебя».
- [ ] **E2.** Убрать P2P/WebRTC/`/api/rtc/*`/`/api/network/*`/туннель/python-воркер как держатель.
- **Не удалять:** Subsonic `/rest/*` и обратимый пароль — это нужно клиентам.

## Следующая сессия: волна в клиенте

Цель: на домашнем экране DMU показывать нашу «волну» (рекомендации сервера).
- Сервер: `GET /api/wave` (Deezer-эвристика) и `/rest/getSimilarSongs2` уже есть; отдать волну
  в Subsonic-форме — проще всего новый `/rest/wave.view` → `{song: [models.child(...)]}`.
- Клиент: выяснить, что сейчас дергает home (`sharedUi/.../ui/screens/home`, `MusicRepository`,
  `ForYouMixer`), и заменить/дополнить вызов на волну.
- Проверка: на телефоне раздел «для тебя» показывает серверную волну, а не случайные/пустые.
- Файлы: `core/app/wave.py`, `core/app/routes/{api,browsing,lists}.py`,
  `client/shared/src/main/.../data/{MusicRepository,ForYouMixer}.kt`,
  `client/sharedUi/src/commonMain/.../ui/screens/home/*`.

## Где нужен Demer

- [ ] **Demer-1.** Деплой на VPS (после B2/E0) — подтвердить и/или доступ.
- [ ] **Demer-2.** Установка клиента на телефон и ПК (adb/вручную APK, exe).
- [ ] **Demer-3.** Смена засветившегося пароля + `worker/.env`.
