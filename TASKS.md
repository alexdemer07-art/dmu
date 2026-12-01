# Dmu v2 — технические задачи

Живой чеклист. Статусы: `[ ]` todo · `[~]` в работе · `[x]` готово · `[!]` нужен Demer.
Дизайн — [2026-12-01-dmu-v2-device-architecture-design.md](docs/plans/2026-12-01-dmu-v2-device-architecture-design.md)
(на пункт «Subsonic вырезаем» **устарел** — см. ниже, обновим позже).

Обновлено: 2026-12-01.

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
- [x] **B3. Офлайн «лайк → скачивание»**: лайк → через 2 с качается; снятие лайка → отмена
  загрузки и удаление файла; снятие во время скачивания → прекращение. Общий слой `shared`
  + отмена в Android/desktop-загрузках (клиентский коммит `e43e5f3`, APK собран).
- [ ] **B4. Волна**: наш `/api/wave` как radio/similar или адаптировать `ForYouMixer` под наши рекомендации.
- [ ] **B5. UI Android/desktop под себя** (брендинг, нужные экраны, разное представление).
- [ ] **B6. Windows-сборка**: JDK 21 + `libmpv-2.dll` → runnable installer (с новой логикой).
- [x] **B7. Яндекс-импорт лайков**: сделано **без токена** — забрали лайки из авторизованной веб-сессии
  (`api.music.yandex.ru`, куки). 321 строка → 288 найдено в Deezer → +288 лайков (стало 293).
  Скрипт `scripts/import_yandex_likes.py` (резолв в Deezer, лайки без очереди на скачивание).
  Автоскачивание на импортированные лайки не сработает (оно реагирует только на новое нажатие).

## Фаза C. Воспроизведение и офлайн (проверка)

- [ ] **C1.** Стрим трека с сервера (Subsonic `/rest/stream`).
- [ ] **C2.** HitMo напрямую (302), YouTube через прокси.
- [ ] **C3.** Лайк → скачано → офлайн-игра с устройства.
- [ ] **C4.** Сервер выключен → любимое играет с диска.
- [ ] **C5.** Приёмка руками на телефоне и ПК.

## Фаза D. Документация (позже — сейчас не трогаем)

- [ ] **D1.** Переписать `STATUS.md`, `plan.md`, `decisions.md` под v2 (Subsonic + NaviCloud).
- [ ] **D2.** `tempus-contract.md` → заменить на актуальный Subsonic-контракт.
- [ ] **D3.** `android/README.md` → под NaviCloud.
- [ ] **D4.** Обновить `HANDOFF.md`.

## Фаза E. Серверные доработки под Subsonic-клиент

- [ ] **E0.** `/rest/stream` и `/rest/download`: для HitMo — **302** на прямую ссылку (клиент качает
  напрямую), для YouTube — прокси.
- [ ] **E1.** Волна в Subsonic (`getSimilarSongs2`/radio), чтобы NaviCloud показывал «для тебя».
- [ ] **E2.** Убрать P2P/WebRTC/`/api/rtc/*`/`/api/network/*`/туннель/python-воркер как держатель.
- **Не удалять:** Subsonic `/rest/*` и обратимый пароль — это нужно клиентам.

## Где нужен Demer

- [ ] **Demer-1.** Деплой на VPS (после B2/E0) — подтвердить и/или доступ.
- [ ] **Demer-2.** Установка клиента на телефон и ПК (adb/вручную APK, exe).
- [ ] **Demer-3.** Смена засветившегося пароля + `worker/.env`.
