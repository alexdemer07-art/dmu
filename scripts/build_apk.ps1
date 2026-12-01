# Сборка итогового APK DMU и раскладка прямо в проект.
#
# Запуск: pwsh -File scripts\build_apk.ps1                 (debug, только локально)
#         pwsh -File scripts\build_apk.ps1 -Release        (release, та же debug-подпись)
#         pwsh -File scripts\build_apk.ps1 -Publish        (debug + выложить на сервер)
#
# Готовый файл: 02_Projects/Dmu/build/DMU.apk — стабильный путь для телефона.
# Папка `build/` в гите не лежит (см. .gitignore воркспейса): APK — артефакт,
# а не исходник. Раньше сборка копировалась в C:\Users\Demer\Downloads руками,
# и «какой из них свежий» приходилось угадывать по дате.
#
# `-Publish` кладёт APK и version.json в статику сервера
# (`/home/demer/dmu/web` → https://music.demerdxbx.ru/DMU.apk). Приложение само
# увидит новую версию в «Настройки → О приложении» и предложит обновиться.

param(
    [switch]$Release,
    [switch]$Publish,
    [string]$RemoteHost = 'demer-ee',
    [string]$RemoteWeb = '/home/demer/dmu/web'
)

$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$client = Join-Path $root 'client'
$gradle = Join-Path $client 'gradlew.bat'
if (-not (Test-Path $gradle)) { throw "нет gradle wrapper: $gradle" }

$task = if ($Release) { ':app:assembleRelease' } else { ':app:assembleDebug' }
$flavorDir = if ($Release) { 'release' } else { 'debug' }
# Release подписывается той же debug-подписью через signingConfig, поэтому Gradle
# кладёт `app-release.apk`, а не `-unsigned`. Оставляем оба имени: если подпись
# когда-нибудь уберут, скрипт не сломается из-за имени файла.
$apkName = if ($Release) { 'app-release.apk' } else { 'app-debug.apk' }

Write-Host "=== gradle $task" -ForegroundColor Cyan
Push-Location $client
try {
    & $gradle $task --console=plain
    if ($LASTEXITCODE -ne 0) { throw "gradle $task упал с кодом $LASTEXITCODE" }
} finally {
    Pop-Location
}

$built = Join-Path $client "app\build\outputs\apk\$flavorDir\$apkName"
if (-not (Test-Path $built) -and $Release) {
    $built = Join-Path $client 'app\build\outputs\apk\release\app-release-unsigned.apk'
}
if (-not (Test-Path $built)) { throw "gradle отработал, а APK не нашёлся: $built" }

$outDir = Join-Path $root 'build'
New-Item -ItemType Directory -Force -Path $outDir | Out-Null
$out = Join-Path $outDir 'DMU.apk'
Copy-Item -Force $built $out

# Версия — из тех же файлов, что читает Gradle: иначе телефон и version.json
# разойдутся, и обновление либо не придёт, либо придёт «назад».
$versionName = ((Select-String -Path (Join-Path $client 'gradle.properties') -Pattern '^navicloudVersion=(.+)$').Matches[0].Groups[1].Value).Trim()
$versionCode = [int]((Select-String -Path (Join-Path $client 'app\build.gradle.kts') -Pattern 'versionCode\s*=\s*(\d+)').Matches[0].Groups[1].Value)
$hash = (Get-FileHash -Algorithm SHA256 $out).Hash.ToLowerInvariant()
$sizeBytes = (Get-Item $out).Length

$manifest = [ordered]@{
    versionCode = $versionCode
    versionName = $versionName
    sha256      = $hash
    sizeBytes   = $sizeBytes
    url         = 'DMU.apk'
}
$versionFile = Join-Path $outDir 'version.json'
$manifest | ConvertTo-Json -Compress | Set-Content -Path $versionFile -Encoding utf8 -NoNewline

$sizeMb = [math]::Round($sizeBytes / 1MB, 1)
Write-Host "APK: $out ($sizeMb МБ, $versionName / code $versionCode, sha256 $($hash.Substring(0, 12))…)" -ForegroundColor Green

if ($Publish) {
    Write-Host "=== publish -> ${RemoteHost}:$RemoteWeb" -ForegroundColor Cyan
    # -O на scp: не полагаемся на права каталога, просто перезаписываем два файла.
    & scp $out "${RemoteHost}:${RemoteWeb}/DMU.apk"
    if ($LASTEXITCODE -ne 0) { throw 'scp APK не прошёл' }
    & scp $versionFile "${RemoteHost}:${RemoteWeb}/version.json"
    if ($LASTEXITCODE -ne 0) { throw 'scp version.json не прошёл' }
    Write-Host "Опубликовано: https://<сервер>/version.json и /DMU.apk" -ForegroundColor Green
}
