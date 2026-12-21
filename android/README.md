# Android: архив

> **АРХИВ (обновлено 2026-12-21).** Актуальный Android-клиент — KMP-приложение в `client/`
> (`app/`, `shared/`, `sharedUi/`). Каталог `android/wrapper/` — старая тонкая WebView-обёртка
> вокруг веб-PWA; спецификация P2P-раздачи через foreground-сервис и WebRTC удалена из
> продукта 2026-12-21 (решение Demer, миграция БД v14). Протокола `/api/rtc/*`,
> `worker/rtc.py` и Android-раздачи больше нет — не реализовывать.

## WebView-обёртка (`wrapper/`)

Тонкое приложение «иконка на домашнем экране + полноэкранно»: один `WebView`,
загружающий `https://music.demerdxbx.ru`. Собирается без Gradle и Android Studio
(только Android SDK): `aapt2` → `javac` → `d8` → `zipalign` → `apksigner`.

```powershell
pwsh -File android\wrapper\build.ps1      # → android\wrapper\build\dmu.apk
adb install -r android\wrapper\build\dmu.apk
```

Внутри: `INTERNET`, cookie-сессия (`CookieManager`, `flush` в `onPause`), разрешение звука
без жеста, «назад» по истории сайта, `allowBackup=false`. Пароля в APK нет: вход руками
один раз, дальше приложение носит cookie. Ограничение: WebView не даёт нормального фона
и локскрина — для этого есть KMP-клиент в `client/`.
