# Сборка итогового APK DMU и раскладка прямо в проект.
#
# Запуск: pwsh -File scripts\build_apk.ps1          (debug)
#         pwsh -File scripts\build_apk.ps1 -Release (release, без подписи)
#
# Готовый файл: 02_Projects/Dmu/build/DMU.apk — стабильный путь для телефона.
# Папка `build/` в гите не лежит (см. .gitignore воркспейса): APK — артефакт,
# а не исходник. Раньше сборка копировалась в C:\Users\Demer\Downloads руками,
# и «какой из них свежий» приходилось угадывать по дате.

param([switch]$Release)

$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$client = Join-Path $root 'client'
$gradle = Join-Path $client 'gradlew.bat'
if (-not (Test-Path $gradle)) { throw "нет gradle wrapper: $gradle" }

$task = if ($Release) { ':app:assembleRelease' } else { ':app:assembleDebug' }
$flavorDir = if ($Release) { 'release' } else { 'debug' }
$apkName = if ($Release) { 'app-release-unsigned.apk' } else { 'app-debug.apk' }

Write-Host "=== gradle $task" -ForegroundColor Cyan
Push-Location $client
try {
    & $gradle $task --console=plain
    if ($LASTEXITCODE -ne 0) { throw "gradle $task упал с кодом $LASTEXITCODE" }
} finally {
    Pop-Location
}

$built = Join-Path $client "app\build\outputs\apk\$flavorDir\$apkName"
if (-not (Test-Path $built)) { throw "gradle отработал, а APK не нашёлся: $built" }

$outDir = Join-Path $root 'build'
New-Item -ItemType Directory -Force -Path $outDir | Out-Null
$out = Join-Path $outDir 'DMU.apk'
Copy-Item -Force $built $out

$sizeMb = [math]::Round((Get-Item $out).Length / 1MB, 1)
$sha = (Get-FileHash -Algorithm SHA256 $out).Hash.Substring(0, 12)
Write-Host "APK: $out ($sizeMb МБ, sha256 $sha…)" -ForegroundColor Green
