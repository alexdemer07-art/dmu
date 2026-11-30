# Dmu v2 — технические задачи

Живой чеклист. Статусы: `[ ]` todo · `[~]` в работе · `[x]` готово · `[!]` нужен Demer.
Дизайн — [2026-12-01-dmu-v2-device-architecture-design.md](docs/plans/2026-12-01-dmu-v2-device-architecture-design.md).

Обновлено: 2026-12-01.

## Фаза A. Сервер (`core/`)

- [x] **A1. `GET /api/source/{track_id}`** — прямая ссылка HitMo без байтов через сервер
  (`{provider, url, mime, expires_at}`). Опирается на существующий резолв + `source_streams`.
- [x] **A2. YouTube в `/api/source`** — отдавать маркер `resolve: "client"` (ссылку достаёт
  устройство, IP-привязка), сервер её не проксирует.
- [x] **A3. `POST /api/auth/token`** — device-токен для нативных клиентов (долгоживущий,
  хранится хешем, отзывается; `Authorization: Bearer`).
- [x] **A4. `/api/stream/{id}` как резервный прокси** — оставлен, проброс `Range`.
- [x] **A5. Тесты** — `/api/source` (HitMo прямая, кэш, протухание, youtube-маркер), токен,
  «байты не идут через сервер». Полный прогон `scripts/test.ps1` зелёный.

## Фаза B. Клиент (форк SimpMusic)

- [x] **B1. Клон SimpMusic + baseline-сборка** as-is.
  Клон `dev` (GPL-3.0) в `02_Projects/Dmu/client` (в `.gitignore` воркспейса), подмодуль `core`
  подтянут, `local.properties` → `S:\Android\Sdk`. Конфигурация Gradle 9.8.1 — ок.
  **Android FOSS `assembleDebug` собран** (`androidApp/build/outputs/apk/debug/`, arm64 68 МБ,
  universal 96 МБ). Windows-desktop baseline — отдельным шагом (libmpv natives, Full-сборка).
- [ ] **B2. Модуль `DmuClient`** — REST к нашему VPS: каталог, волна, лайки, `/api/source`,
  `/api/auth/token`.
- [ ] **B3. Источник каталога = наш REST** (primary вместо YouTube Music).
- [ ] **B4. Экран настроек сервера + вход** (адрес, логин, токен).
- [ ] **B5. Сборка Android + Windows, логин + каталог** — первый «оно работает».
- [ ] **B6. Фолбэк-резолвер**: YouTube через `kotlinYtmusicScraper` (уже есть) + парсер
  HitMo на Kotlin (Jsoup).
- [ ] **B7. «Лайк → скачивание»** + очередь офлайн-лайков.
- [ ] **B8. Политика памяти** — не занимать последние ~10% места, любимое не вытеснять.

## Фаза C. Воспроизведение и офлайн

- [ ] **C1. HitMo**: сервер-ссылка → стрим с CDN.
- [ ] **C2. YouTube**: клиент-резолв → стрим.
- [ ] **C3. Лайк → скачалось → офлайн-игра** с диска.
- [ ] **C4. Сервер выключен**: любимое играет, поиск и волна идут через интернет.
- [ ] **C5. Приёмка руками** на телефоне и ПК.

## Фаза D. Документация

- [ ] **D1. Переписать** `STATUS.md`, `plan.md`, `decisions.md` под v2.
- [ ] **D2. Удалить** `tempus-contract.md` (Subsonic больше не нужен).
- [ ] **D3. Переписать** `android/README.md` под форк SimpMusic.
- [ ] **D4. Обновить** `HANDOFF.md`.

## Фаза E. Чистка кода (после первого рабочего релиза)

- [ ] **E1.** Удалить Subsonic `/rest/*` + `subsonic_password_enc` + обратимый пароль.
- [ ] **E2.** Удалить WebRTC/`/api/rtc/*`/`/api/network/*`/`peers`/`peer_blobs`/туннель.
- [ ] **E3.** Убрать python-воркер как держателя; `hitmo.py` → `core/`.
- [ ] **E4.** Миграция БД: убрать неиспользуемые таблицы/колонки.

## Где нужен Demer

- [ ] **Demer-1.** Деплой на VPS (после фазы A) — подтвердить и/или дать доступ.
- [ ] **Demer-2.** Установка клиента на телефон (после B5) — adb или вручную APK.
- [ ] **Demer-3.** Смена засветившегося пароля + `worker/.env`.
