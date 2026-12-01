# HANDOFF — Dmu

Обновлено: 2026-12-01 · состояние после сессии «DMU-клиент, русский, иконка».

## Цель

Свой музыкальный сервис: лёгкий VPS-мозг (каталог, волна, лайки, резолв) + полноценные
клиенты, где любимое хранится на устройстве. Сейчас курс — **мобильный клиент Android**,
ПК отложен.

## Состояние (проверяемое)

- **Сервер** `music.demerdxbx.ru`: `/healthz` 200; поиск `/rest/search3` ходит в живой Deezer
  (коммит `35be0de`, задеплоено). `dmu-core` systemd на `/home/demer/dmu`, рестарт ок.
- **Лайки аккаунта `demer`: 293.** Из них 288 импортированы из Яндекс.Музыки (без токена —
  из авторизованной веб-сессии, `api.music.yandex.ru`; скрипт `scripts/import_yandex_likes.py`).
- **Клиент = форк NaviCloud** (`akinozgen/navicloud`, GPL-3.0, Kotlin Multiplatform) в
  `02_Projects/Dmu/client` (свой git, в `.gitignore` воркспейса). `:shared` — логика, `:sharedUi`
  — UI (android/desktop), `:desktop` — Windows.
- **Сделано в клиенте:** переименование в **DMU** (`app_name`, `AppInfo.NAME`); **русский** язык
  (`ru.json`, `RuStrings`, `AppLanguage.RUSSIAN`, выбор в настройках); версия **0.1.0-dmu** в
  «О приложении»; **иконка** — оранжевый призрак в наушниках (адаптивная, foreground + градиент);
  «**лайк → скачивание**» (2 с, снятие = отмена+удаление) и **сверка любимого при запуске**
  (докачивает недостающее).
- **Сборки зелёные:** `:app:assembleDebug` (APK 75.5 МБ), `:desktop:compileKotlin`.
- **APK для телефона:** `C:\Users\Demer\Downloads\DMU.apk` (debug, ставится поверх прошлого).
- Клиентские коммиты: `e43e5f3` (like-download), `53f46e4` (sync при старте), `49843a9`
  (DMU+RU+version), иконка — отдельным коммитом. Воркспейс: `35be0de`, `40af1d1`, `44717d0`.

## Решения и почему

- **Subsonic оставляем** (не вырезаем): сервер уже его отдаёт, а зрелые клиенты дают офлайн и
  локальную библиотеку. Обратимый пароль (`subsonic_password_enc`) — цена протокола.
- **База клиента — NaviCloud**, а не SimpMusic: одна логика (`:shared`), разные UI, уже
  Subsonic + офлайн, GPL-3.0. SimpMusic-клон удалён.
- **ПК отложен**: общий код компилируется; установщик соберём после мобилки (JDK 21 + libmpv-2.dll).
- **Иконка** взята из готовой картинки Demer; свой рисовальный пайплайн — на потом.

## Открытые петли

- **Волна в клиенте** — вынесена в отдельную сессию (см. `TASKS.md` → «Следующая сессия»).
- **E0:** `/rest/stream`/`/rest/download` — HitMo отдавать 302 на прямую ссылку, YouTube прокси.
- **P3:** импорт лайков не идеален (28 из 316 не нашлись в Deezer) — при желании добрать.
- **Demer-3:** сменить засветившийся пароль + `worker/.env`.
- **Документация** (`STATUS.md`, `plan.md`, `decisions.md`, `tempus-contract.md`,
  `android/README.md`) — устарела под v2, обновить отдельно.

## Дальше — 3 шага

1. **Волна в клиенте** (отдельная сессия): `/rest/wave.view` на сервере + врезка в home
   NaviCloud (`MusicRepository`/`ForYouMixer`).
2. **E0** на сервере: 302 для HitMo, прокси для YouTube.
3. **ПК-сборка**: JDK 21 + `libmpv-2.dll` → Windows installer с нашими правками.

## Где копать

- [TASKS.md](TASKS.md) — живой чеклист и бриф на волну.
- Сервер: `core/app/{wave,catalog,sources}.py`, `core/app/routes/{api,browsing,lists,player}.py`.
- Клиент: `02_Projects/Dmu/client` (`shared/.../data`, `sharedUi/.../ui`, `app`, `desktop`).
- Скрипты: [import_yandex_likes.py](scripts/import_yandex_likes.py),
  [make_adaptive_icon.py](scripts/make_adaptive_icon.py).
- Деплой: `scp core/app/routes/lists.py demer-ee:/home/demer/dmu/app/routes/` + `sudo systemctl
  restart dmu-core`; тесты: `pwsh -File scripts/test.ps1`.
