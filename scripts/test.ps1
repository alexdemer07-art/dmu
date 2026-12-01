# Все тесты проекта: бэкенд (pytest) и веб-клиент (node:test).
# Запуск: pwsh -File scripts/test.ps1

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'

if (-not (Test-Path $python)) {
    throw "Нет venv: $python. Создай: py -m venv .venv; .\.venv\Scripts\python.exe -m pip install -r core\requirements.txt"
}

Write-Host '=== pytest (dmu-core + worker)' -ForegroundColor Cyan
& $python -m pytest $root -q
if ($LASTEXITCODE -ne 0) { throw 'pytest failed' }

Write-Host '=== node:test (web client)' -ForegroundColor Cyan
# node --test не понимает абсолютные Windows-пути: передаём относительные со слэшами.
Push-Location $root
try {
    $jsTests = @(Get-ChildItem 'core\web\tests' -Filter '*.test.mjs' |
        ForEach-Object { "core/web/tests/$($_.Name)" })
    if (-not $jsTests) { throw 'нет js-тестов' }
    & node --test @jsTests
    if ($LASTEXITCODE -ne 0) { throw 'node tests failed' }
} finally {
    Pop-Location
}

Write-Host '=== js syntax of web assets' -ForegroundColor Cyan
& node --check (Join-Path $root 'core\web\lib.mjs')
& node --check (Join-Path $root 'core\web\app.mjs')
& node --check (Join-Path $root 'core\web\listen.mjs')
& node --check (Join-Path $root 'core\web\admin.mjs')
if ($LASTEXITCODE -ne 0) { throw 'js syntax check failed' }

Write-Host 'all tests passed' -ForegroundColor Green
