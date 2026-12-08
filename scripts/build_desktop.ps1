# Сборка portable-дистрибутива десктопа и (опц.) публикация.
# Запуск: pwsh -File scripts\build_desktop.ps1            (только собрать ZIP)
#         pwsh -File scripts\build_desktop.ps1 -Publish   (выложить на сервер)
#
# Результат: build/DMU-windows.zip (содержимое app-image в корне) +
#            build/desktop-version.json (versionCode/versionName/sha256/size/url).
# Приложение в «Настройки → Обновление приложения» качает ZIP, распаковывает
# поверх папки установки, перезапускается, ZIP удаляет.

param(
    [switch]$Publish,
    [string]$RemoteHost = 'demer@demerdxbx.ru',
    [string]$RemoteWeb = '/home/demer/dmu/web'
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$client = Join-Path $root 'client'
$gradle = Join-Path $client 'gradlew.bat'

if (-not $env:JAVA_HOME) { $env:JAVA_HOME = 'C:\Program Files\Eclipse Adoptium\jdk-17.0.20.101-hotspot' }

Write-Host '=== gradle :desktop:createDistributable' -ForegroundColor Cyan
Push-Location $client
try {
    & $gradle ':desktop:createDistributable' --console=plain
    if ($LASTEXITCODE -ne 0) { throw "gradle упал с кодом $LASTEXITCODE" }
} finally { Pop-Location }

$appDir = Join-Path $client 'desktop\build\compose\binaries\main\app\DMU'
if (-not (Test-Path $appDir)) { throw "нет app-image: $appDir" }

$outDir = Join-Path $root 'build'
New-Item -ItemType Directory -Force -Path $outDir | Out-Null
$zip = Join-Path $outDir 'DMU-windows.zip'
if (Test-Path $zip) { Remove-Item $zip -Force }

Write-Host '=== zip app-image' -ForegroundColor Cyan
Add-Type -AssemblyName System.IO.Compression.FileSystem
# includeBaseDirectory=$false → содержимое (DMU.exe, app/, runtime/) в корне ZIP
[System.IO.Compression.ZipFile]::CreateFromDirectory($appDir, $zip, [System.IO.Compression.CompressionLevel]::Optimal, $false)

$versionName = ((Select-String -Path (Join-Path $client 'gradle.properties') -Pattern '^navicloudVersion=(.+)$').Matches[0].Groups[1].Value).Trim()
$versionCode = [int]((Select-String -Path (Join-Path $client 'shared\src\main\kotlin\com\ozgen\navicloud\AppInfo.kt') -Pattern 'DESKTOP_VERSION_CODE\s*=\s*(\d+)').Matches[0].Groups[1].Value)
$hash = (Get-FileHash -Algorithm SHA256 $zip).Hash.ToLowerInvariant()
$size = (Get-Item $zip).Length

$manifest = [ordered]@{
    versionCode = $versionCode
    versionName = $versionName
    sha256      = $hash
    sizeBytes   = $size
    url         = 'DMU-windows.zip'
}
$vf = Join-Path $outDir 'desktop-version.json'
$manifest | ConvertTo-Json -Compress | Set-Content -Path $vf -Encoding utf8 -NoNewline

$sizeMb = [math]::Round($size / 1MB, 1)
Write-Host "ZIP: $zip ($sizeMb МБ, $versionName / code $versionCode, sha256 $($hash.Substring(0,12))…)" -ForegroundColor Green

if ($Publish) {
    Write-Host "=== publish -> ${RemoteHost}:$RemoteWeb" -ForegroundColor Cyan
    & scp $zip "${RemoteHost}:${RemoteWeb}/DMU-windows.zip"
    if ($LASTEXITCODE -ne 0) { throw 'scp ZIP не прошёл' }
    & scp $vf "${RemoteHost}:${RemoteWeb}/desktop-version.json"
    if ($LASTEXITCODE -ne 0) { throw 'scp desktop-version.json не прошёл' }
    Write-Host 'Опубликовано: /desktop-version.json и /DMU-windows.zip' -ForegroundColor Green
}
