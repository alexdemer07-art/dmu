# Dmu — Windows-десктоп: архитектурное решение

**Дата:** 2026-12-07 · **Статус:** Accepted · **Decider:** Demer

Самодостаточный документ: его можно отдать агенту без контекста. Цель — получить
работающее Windows 11 десктоп-приложение **Dmu**.

---

## Цель

Одна строка: собранное и запущенное Windows-приложение Dmu — Subsonic-плеер против
`https://music.demerdxbx.ru`, путь «вход → каталог → поиск → волна → игра → лайк →
лайкнутое играет офлайн».

## Не-цели

- НЕ слияние с python-воркером (`worker/` остаётся отдельным процессом).
- НЕ переезд на SimpMusic / устройство-центричную архитектуру v2.
- НЕ распространение другим людям, НЕ автообновление, НЕ подпись.
- НЕ полировка мини-плеера, LAN-remote, эквалайзера и медиа-кнопок: они должны «не
  крашить», а не быть идеальными.

## Подход

Дособрать уже существующий desktop-таргет форка NaviCloud (Kotlin Multiplatform +
Compose Multiplatform, модуль `client/desktop/`): переименовать пользовательские
строки в «DMU», положить `libmpv-2.dll`, собрать exe и прогнать ядро на живом
сервере. Ничего не переписываем.

## Требование: единое ядро и единый аккаунт

- **Одна кодовая база.** `:shared` — модели, сеть Subsonic, репозиторий, очередь,
  аудио-контракт, i18n; `:sharedUi` — **все экраны** на Compose Multiplatform. `:app`
  (Android, Media3) и `:desktop` (Windows, libmpv/трей/SMTC) — тонкие платформенные
  оболочки. Логику правим только в `:shared`/`:sharedUi`; оболочки — только платформенное.
- **Один аккаунт.** Правда на сервере Dmu (`users`, `user_id` в лайках/истории/волне).
  Оба клиента входят в `music.demerdxbx.ru` по Subsonic (`u+p` / `t+s`) → одинаковые
  лайки, история, волна. Офлайн-копии — локальный кэш на каждом устройстве, это **не**
  расхождение логики.
- **Полноценный ПК, не обёртка.** desktop-модуль уже даёт libmpv, трей, мини-плеер,
  SMTC (медиа-кнопки Windows), эквалайзер, remote-control, скачивание.
- **НЕ делать отдельное десктоп-приложение со своей логикой.** Это нарушило бы
  требование «ядро одно».

## Текущее состояние (проверено)

- Форк NaviCloud, версия `0.1.9-dmu` / `versionCode 28` (`client/gradle.properties`,
  `client/app/build.gradle.kts:18`). Android-APK `DMU.apk` уже на проде.
- Модуль `client/desktop/` **компилируется** (в `desktop/build/classes/...` лежат
  скомпилированные классы), но exe/инсталлер на этой машине **не собирались**:
  jpackage-JDK отсутствует (`~/.navicloud-build` не существует).
- Сервер уже зашит: `AppInfo.DEFAULT_SERVER_URL = "https://music.demerdxbx.ru"`
  (`client/shared/src/main/kotlin/com/ozgen/navicloud/AppInfo.kt:15`), а
  `AppInfo.NAME = "DMU"` уже стоит.
- **`libmpv-2.dll` в репо нет** (`desktop/packaging/windows-x64/` отсутствует). Это
  жёсткая зависимость: `MpvEngine` грузит её через JNA в конструкторе и при
  отсутствии **падает на старте** (`desktop/.../MpvEngine.kt:44-47`), а не деградирует.

## Решение

1. Строим desktop-таргет NaviCloud как есть — Subsonic-клиент, без правок логики.
2. Пользовательские строки `NaviCloud` → `DMU` (полный список в разделе «Брендинг»).
3. `libmpv-2.dll` — берём shinchiro-сборку, кладём локально, в git не коммитим.
4. Сборка: `:desktop:createDistributable` (app-image с `DMU.exe`) + опционально
   NSIS-инсталлер `DMU-Setup.exe`.

## Рассмотренные варианты

| Вариант | Вердикт | Почему |
|---|---|---|
| **A. Дособрать desktop NaviCloud** | **принят** | таргет уже есть и компилируется; быстрее всего; сервер уже Subsonic-совместим |
| B. Плеер + воркер (ПК как узел) | отклонён/отложен | слияние с `worker/` — отдельная большая работа, сейчас не нужна |
| C. v2 / SimpMusic (устройство-центричная) | отклонён/отложен | реализация с нуля + правки сервера; блокирует десктоп на недели |

## Последствия

**Плюсы:** рабочий десктоп за одну итерацию; одна кодовая база с Android; Subsonic
даёт бесплатно каталог/поиск/волну/лайки/стрим против Dmu.

**Минусы:** тянем чужой форк (бета-качество NaviCloud); `libmpv` — GPL-бинарь,
который надо держать вне git; переименование только текста — пакет остаётся
`com.ozgen.navicloud`.

## Опенсорс-референсы (проверено по GitHub API 2026-12-07)

«Одно ядро + Android + Windows + один аккаунт» — не гипотеза, есть живые проекты.

| Проект | ★ | Лицензия | Что подтверждает |
|---|---|---|---|
| `akinozgen/navicloud` (наша база) | 1 | GPL-3.0 | Kotlin KMP: `shared/` + `sharedUi/` + `app/` + `desktop/`, Android+Windows+Linux |
| `maxrave-dev/SimpMusic` | 14 400 | GPL-3.0 | Kotlin KMP: `composeApp/` + `androidApp/` + `desktopApp/` — одно ядро + десктоп |
| `JetBrains/kotlinconf-app` | 3 581 | Apache-2.0 | официальный KMP, Android+iOS+Desktop, общий UI |
| `Kotlin/KMP-App-Template` | 700 | Apache-2.0 | шаблон «shared UI» под Android+Desktop |
| `JetBrains/compose-multiplatform` | 19 514 | Apache-2.0 | фреймворк, на котором всё это |
| `jeffvli/feishin` | 10 610 | GPL-3.0 | «полноценный» desktop-клиент Subsonic (референс фич/UX, Electron) |
| `supersonic-app/supersonic` | 2 446 | GPL-3.0 | desktop-клиент Subsonic (Go), референс UX |

**Риск базы:** NaviCloud — 1★ хобби-проект. Но он уже собран и Android-APK 0.1.9
работает на проде, desktop-модуль компилируется — рабочая база, не игрушка. Переезд
на более здоровую базу (SimpMusic, 14k★, тоже KMP+desktop) = v2-rewrite; отложен.

---

## Спецификация реализации (для исполняющего агента)

### Инвариант целостности (прочитать первым)

`packageName` в `desktop/build.gradle.kts` определяет **имя exe и имя папки
app-image**. Если меняешь его, обязаны синхронно совпасть три места:
`desktop/build.gradle.kts` (packageName), `installer/navicloud.iss` (AppName и AppDir),
`scripts/build-release.bat` (APPDIR). Ниже все правки уже согласованы — меняй их
вместе, по одной не вноси.

### 1. libmpv-2.dll (обязательно, иначе краш на старте)

- Взять **shinchiro**-сборку libmpv для Windows («mpv-player-windows» на SourceForge,
  каталог `libmpv`, файл `libmpv-x86_64-w64-mingw32-*.zip`; альтернатива — zhongfly
  `mpv-libmpv`). Внутри архива лежит `libmpv-2.dll`.
- Положить в `client/desktop/packaging/windows-x64/libmpv-2.dll` (каталог создать).
  Именно `windows-x64`, потому что `desktop/build.gradle.kts:51` задаёт
  `appResourcesRootDir = packaging`, а Compose раскладывает платформенные подкаталоги
  в ресурсы приложения; `MpvEngine.resolveDllDir()` ищет dll именно в
  `compose.application.resources.dir`.
- Добавить `desktop/packaging/windows-x64/` в `client/.gitignore` (бинарь ~30–40 МБ,
  GPL — в git не коммитим).

### 2. Брендинг: полный список правок

| Файл | Строка | Было → стало |
|---|---|---|
| `client/desktop/build.gradle.kts` | 39 | `packageName = "NaviCloud"` → `"DMU"` |
| `client/desktop/src/main/kotlin/com/ozgen/navicloud/desktop/Main.kt` | 366 | `title = "NaviCloud"` → `"DMU"` |
| `client/desktop/src/main/kotlin/com/ozgen/navicloud/desktop/Main.kt` | 332 | `?: "NaviCloud"` → `?: "DMU"` (tooltip трея) |
| `client/desktop/src/main/kotlin/com/ozgen/navicloud/desktop/MpvEngine.kt` | 55 | `opt("audio-client-name", "NaviCloud")` → `"DMU"` (имя в микшере громкости) |
| `client/desktop/src/main/kotlin/com/ozgen/navicloud/desktop/DesktopSettings.kt` | 204 | `"NaviCloud • $it"` → `"DMU • $it"` (имя устройства по умолчанию) |
| `client/desktop/src/main/kotlin/com/ozgen/navicloud/desktop/LinuxTray.kt` | 157, 166 | `"NaviCloud"` → `"DMU"` (только Linux, необязательно) |
| `client/shared/src/main/i18n/{en,tr,de,ru}.json` | строки со словом `NaviCloud` | `NaviCloud` → `DMU` (`homeMixBadge`, `homeMixPlaylistComment`, `licensesIntro`, `deviceDefaultDesktopName`) |
| `client/desktop/installer/navicloud.iss` | 6, 26, 12 | `AppName "NaviCloud"` → `"DMU"`; `OutputBaseFilename "NaviCloud-Setup"` → `"DMU-Setup"`; AppDir `..\build\compose\binaries\main\app\NaviCloud` → `..\build\compose\binaries\main\app\DMU` |
| `client/scripts/build-release.bat` | 76, 81 | APPDIR `...\app\NaviCloud` → `...\app\DMU`; вывод `NaviCloud-Setup.exe` → `DMU-Setup.exe` |

Дополнительно (опционально): `Company "ozgen"` в `.iss` → `"Demer"`; SMTC-хелпер
`client/desktop/smtc-helper/src/main.rs:62` `"NaviCloud"` → `"DMU"` — только если
вообще собираешь SMTC (он отложен).

### 3. Что НЕ трогать

- Kotlin-пакет `com.ozgen.navicloud.*` (сотни файлов, переименование = чурн без пользы).
- `mainClass = "com.ozgen.navicloud.desktop.MainKt"` в `build.gradle.kts:29`.
- mDNS-тип `_navicloud._tcp.local.` (протокол LAN-remote, отложен).
- Каталоги состояния `~/.navicloud/*` (`servers.json`, `queue.json`, `image_cache`,
  `music/`, `settings.json` и т.д.) — внутренние, переименование не даёт выгоды.
- Имя Rust-бинаря `navicloud-smtc` и `AppId` GUID в `.iss` (стабильный ключ апгрейда).
- Иконки `navicloud.ico` / `navicloud.png` / `navicloud-tray.png` — оставляем как есть:
  своего логотипа Dmu нет, генерация — отдельная задача, не блокирует.

### 4. Сборка

- Достаточно **JDK 17+ с jpackage** (проект целит JVM 17) — JDK 21 не обязателен.
  На машине Demer: `C:\Program Files\Eclipse Adoptium\jdk-17.0.20.101-hotspot`. Проверка:
  `scripts\build-release.bat check` или просто `JAVA_HOME` = этот JDK.
- **jpackage требует числовой `--app-version`.** `0.1.9-dmu` невалиден → в
  `desktop/build.gradle.kts` стоит `packageVersion = project.version.toString().substringBefore('-').substringBefore('+')`.
- Только app-image (для личного ПК достаточно, без инсталлятора):
  ```powershell
  cd client
  $env:JAVA_HOME="<JDK21>"
  .\gradlew.bat :desktop:createDistributable --console=plain
  ```
  Результат: `client/desktop/build/compose/binaries/main/app/DMU/DMU.exe`.
- С инсталлятором (опционально): `.\scripts\build-release.bat desktop`
  (нужен Inno Setup 6 ISCC) → `DMU-Setup.exe` на Рабочем столе.

### 5. Проверка (smoke, руками)

1. `scripts\build-release.bat check` — пути к jpackage-JDK (и ISCC, если нужен) зелёные.
2. Сборка успешна, существует `DMU.exe`.
3. Запуск `DMU.exe`: заголовок окна **«DMU»**, экран входа с предзаполненным
   `https://music.demerdxbx.ru`.
4. Вход → каталог открылся → поиск находит трек → «For You»/волна отдаёт список →
   трек **играет** (значит `libmpv` загрузился) → лайк → трек появился в «Любимое».
5. В микшере громкости Windows процесс зовётся **«DMU»**.
6. `grep -rn "NaviCloud" client/desktop/src client/shared/src/main/i18n` — в
   пользовательских строках не осталось (допустимы только `com.ozgen.navicloud` и
   `_navicloud` mDNS).

## Риски

- **libmpv нет → краш на старте**, а не деградация (`MpvEngine` бросает в init).
- **SMTC-хелпер отсутствует** → медиа-кнопки молча выключены (это ок, отложено).
- **Смена packageName без правки `.iss`/`.bat`** → инсталлер соберёт не то. Закрыто
  инвариантом выше.
- **i18n общий с Android**: правка `NaviCloud` → `DMU` в `shared/src/main/i18n`
  затронет и Android-клиент (там это тоже желаемая чистка, APK уже «DMU»).
- YouTube-поиск медленный на 1 vCPU сервера — заложено в архитектуре Dmu, не наше.

## Откат

Вернуть `packageName` на `"NaviCloud"` и откатить строки из таблицы брендинга.
`libmpv-2.dll` и записи `.gitignore` можно просто удалить — на код не влияют.
