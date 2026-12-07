# Dmu — Windows-десктоп: задачи

**Дизайн/ADR:** [2026-12-07-dmu-windows-desktop-app-adr.md](2026-12-07-dmu-windows-desktop-app-adr.md)
**Дата:** 2026-12-07

Работа = дособрать desktop-таргет форка NaviCloud как плеер **Dmu** для личного
Windows 11. Каждая задача оставляет приложение собираемым и проверяемым. Порядок —
по зависимостям. Команды — PowerShell (`pwsh`), из папки, указанной в `Verify`.

---

### T0 — Подтвердить toolchain jpackage (JDK 21)

**Goal:** известен точный `JAVA_HOME` полного JDK 21 с `jpackage` (или он установлен).
**Touch:** окружение (переменные), файлов репозитория не трогает.
**Done when:**
- [ ] `scripts\build-release.bat check` печатает живой путь к jpackage-JDK (не `YOK!`);
- [ ] `jpackage --version` отвечает номером 21.x.
**Verify:**
```powershell
cd client
$env:JAVA_HOME="<путь к JDK 21>"
.\scripts\build-release.bat check
```
→ строка `jpackage JDK: <путь> OK`.
**Depends on:** —
**Risk / rollback:** JDK 21 с jpackage может отсутствовать (JBR его не содержит). Тогда
поставить Temurin 21. Timebox: 30 минут; артефакт — рабочий `JAVA_HOME`.

---

### T1 — Положить `libmpv-2.dll` и убрать из git

**Goal:** аудио-движок грузится; без dll приложение падает на старте.
**Touch:**
- create: `client/desktop/packaging/windows-x64/libmpv-2.dll`
- modify: `client/.gitignore` (добавить `desktop/packaging/windows-x64/`)
**Done when:**
- [ ] файл существует, размер > 1 МБ, разрядность x86_64 (из shinchiro libmpv build);
- [ ] `git status` не показывает dll.
**Verify:**
```powershell
Test-Path client\desktop\packaging\windows-x64\libmpv-2.dll      # → True
git check-ignore -v client/desktop/packaging/windows-x64/libmpv-2.dll  # → строка из .gitignore
```
**Depends on:** —
**Risk / rollback:** неверная разрядность (нужен x86_64) → `MpvEngine` не загрузится.
Откат: удалить файл и строку из `.gitignore`.

---

### T2 — Переименовать пользовательские строки NaviCloud → DMU

**Goal:** окно, трей, микшер громкости, настройки и i18n показывают «DMU».
**Touch (modify):**
- `client/desktop/src/main/kotlin/com/ozgen/navicloud/desktop/Main.kt` (стр. 366 `title`, 332 tooltip)
- `.../desktop/MpvEngine.kt` (стр. 55 `audio-client-name`)
- `.../desktop/DesktopSettings.kt` (стр. 204 имя устройства)
- `.../desktop/LinuxTray.kt` (стр. 157, 166 — необязательно)
- `client/shared/src/main/i18n/{en,tr,de,ru}.json` — все строки со словом `NaviCloud`
**Done when:**
- [ ] в пользовательских строках не осталось `NaviCloud`;
- [ ] `:desktop` собирается (i18n-JSON валиден).
**Verify:**
```powershell
cd client
rg -n "NaviCloud" desktop\src shared\src\main\i18n
# → в выдаче остались ТОЛЬКО идентификаторы (NaviCloudRoot, NaviCloudTheme,
#   NaviCloudIconPainter) и ссылки com.ozgen.navicloud; строковых литералов и
#   JSON-значений "NaviCloud" не осталось
.\gradlew.bat :desktop:assemble --console=plain   # → BUILD SUCCESSFUL
```
**Depends on:** —
**Risk / rollback:** i18n общий с Android — строки `homeMixBadge`/`licensesIntro`
изменятся и в Android (желаемо, APK уже «DMU»). Откат: `git checkout` файлов.

---

### T3 — Пакетная идентичность: `DMU.exe` и `DMU-Setup.exe`

**Goal:** артефакт сборки называется `DMU.exe`, инсталлер — `DMU-Setup.exe`.
**Touch (modify, только вместе — «инвариант целостности»):**
- `client/desktop/build.gradle.kts` (стр. 39 `packageName = "DMU"`)
- `client/desktop/installer/navicloud.iss` (стр. 6 `AppName`, 12 `AppDir`→`...\app\DMU`, 26 `OutputBaseFilename "DMU-Setup"`)
- `client/scripts/build-release.bat` (стр. 76 `APPDIR`→`...\app\DMU`, 81 вывод `DMU-Setup.exe`)
**Done when:**
- [ ] три места согласованы по имени `DMU`;
- [ ] после сборки существует `desktop/build/compose/binaries/main/app/DMU/DMU.exe`.
**Verify:**
```powershell
cd client
$env:JAVA_HOME="<JDK 21>"
.\gradlew.bat :desktop:createDistributable --console=plain
Test-Path desktop\build\compose\binaries\main\app\DMU\DMU.exe   # → True
```
**Depends on:** T0
**Risk / rollback:** рассинхрон трёх мест → инсталлер/скрипт соберут не то. Откат:
вернуть `packageName = "NaviCloud"` и строки `.iss`/`.bat`.

---

### T4 — Запуск на живом сервере: ядро работает

**Goal:** приложение стартует и проходит путь «вход → каталог → поиск → волна →
игра → лайк».
**Touch:** правки только если найдены баги (не расширять скоуп).
**Done when (ручной smoke):**
- [ ] `DMU.exe` стартует, заголовок окна **DMU**, вход с предзаполненным `https://music.demerdxbx.ru`;
- [ ] вход проходит, каталог открывается, поиск находит трек;
- [ ] «For You»/similar (волна через `getSimilarSongs2`) отдаёт список;
- [ ] трек **играет** (значит `libmpv` загрузился);
- [ ] лайк ставится, трек появляется в «Любимое»;
- [ ] в микшере громкости Windows процесс называется **DMU**.
**Verify:** ручной прогон по списку выше + скриншот окна.
**Depends on:** T1, T2, T3
**Risk / rollback:** «волна» на десктопе может быть подписана иначе в UI (For You vs
Similar) — принять как есть, если список треков приходит. Если сервер/поддомен
лежит — отметить отдельно, не блокироваться.

---

### T5 — (опционально) Инсталлер `DMU-Setup.exe`

**Goal:** пользовательский установщик для удобной установки (для личного ПК не обязателен).
**Touch:** без правок; запуск скрипта.
**Done when:**
- [ ] `DMU-Setup.exe` создан, ставится без UAC, ярлык запускает `DMU.exe`.
**Verify:**
```powershell
cd client
$env:NAVICLOUD_JDK="<JDK 21>"; $env:NAVICLOUD_ISCC="<путь к ISCC.exe>"
.\scripts\build-release.bat desktop
Test-Path "$env:USERPROFILE\Desktop\DMU-Setup.exe"   # → True
```
**Depends on:** T3
**Risk / rollback:** нужен Inno Setup 6. Не нужен — пропустить; откат ни на что не влияет.

---

### T6 — Полный прогон тестов (гейт)

**Goal:** правки не сломали клиент и сервер; i18n/shared валидны.
**Touch:** без правок.
**Done when:**
- [ ] клиентские тесты зелёные с числом;
- [ ] серверно-вебовые тесты зелёные с числом (по правилу «перед деплоем — весь набор»).
**Verify:**
```powershell
cd client
.\gradlew.bat :shared:test --console=plain          # → BUILD SUCCESSFUL, N тестов
cd ..
pwsh -File scripts/test.ps1                          # → pytest + node, зелёные, N тестов
```
**Depends on:** T2 (i18n/shared); прогонять последней.
**Risk / rollback:** правки в этой работе — конфиг/брендинг (уровень 0), новых юнит-тестов
не требуют; гейт ловит поломку сборки/JSON. Откат: `git revert` соответствующих задач.

---

## Порядок и контроль

Порядок исполнения: **T0 → T1 → T2 → T3 → T4 → T6**, инсталлер T5 — по желанию.
Перед сдачей — чек-лист:

- [ ] каждая задача имеет наблюдаемый критерий готовности (не «внутренний»);
- [ ] у каждой есть `Verify`-команда или явный ручной smoke;
- [ ] каждое решение из ADR покрыто задачей, лишнего скоупа нет;
- [ ] последняя задача гоняет полный набор тестов проекта;
- [ ] UI-изменения (T2, T4) закрыты ручным smoke-шагом.

---

## Факты из исполнения (2026-12-07, на машине Demer)

- **T0:** JDK 21 не нужен — проект целит **JVM 17** (`jvmTarget = "17"` во всех модулях),
  Gradle 8.13 и jpackage от JDK 17 работают. На машине:
  `C:\Program Files\Eclipse Adoptium\jdk-17.0.20.101-hotspot` (Temurin, с jpackage).
- **T1:** `libmpv-2.dll` добыт из zhongfly `mpv-dev-x86_64-*.7z` (GPL), 117.7 МБ;
  `desktop/packaging/` уже в `.gitignore` (стр. 18) — отдельная строка не нужна.
- **T2:** кроме таблицы, переименованы ещё **заголовки окон**: `MiniPlayer.kt` («DMU Mini»),
  `MiniVinylWindow.kt` («DMU Plak»), `MprisController.kt` (Identity «DMU»). i18n — только
  `en/tr/de` (в `ru.json` слова NaviCloud нет).
- **T3 (главные грабли):** jpackage требует **числовой** `--app-version`; `0.1.9-dmu` падает
  с `Version [0.1.9-dmu] contains invalid component [9-dmu]`. Фикс в `desktop/build.gradle.kts`:
  `packageVersion = project.version.toString().substringBefore('-').substringBefore('+')`
  (в «О приложении» версия `0.1.9-dmu` остаётся). Не забыть — иначе сборка app-image падает.
- **T3:** app-image → `client/desktop/build/compose/binaries/main/app/DMU/DMU.exe`;
  `libmpv-2.dll` кладётся в `DMU/app/resources/` (это и есть `compose.application.resources.dir`
  = `$APPDIR/resources`), app-image ≈ 287 МБ + 118 МБ dll.
- **T4:** `DMU.exe` стартует, окно «DMU», живёт 12 с без падения → libmpv загрузился.
  Ручной сценарий (логин/волна/игра/лайк) — за Demer.
- **T5:** инсталлер не собирался (нужен Inno Setup 6). Для личного ПК достаточно app-image `DMU.exe`.
- **T6:** 20 (`:shared:test`) + 62 (node) + 788 (pytest) = **870 тестов, 0 падений**.

