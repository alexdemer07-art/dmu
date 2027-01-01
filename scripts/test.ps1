# Все тесты проекта: бэкенд (pytest) и веб-клиент (node:test).
# Запуск: pwsh -File scripts/test.ps1

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'

if (-not (Test-Path $python)) {
    throw "Нет venv: $python. Создай: py -m venv .venv; .\.venv\Scripts\python.exe -m pip install -r core\requirements.txt"
}

Push-Location (Join-Path $root 'core/frontend')
try {
    & npm ci
    if ($LASTEXITCODE -ne 0) { throw 'npm ci failed' }
    & npm test
    if ($LASTEXITCODE -ne 0) { throw 'frontend tests failed' }
    & npm run build
    if ($LASTEXITCODE -ne 0) { throw 'Next.js build failed' }
} finally {
    Pop-Location
}

& $python -m pytest (Join-Path $root 'core/tests') -q
if ($LASTEXITCODE -ne 0) { throw 'pytest failed' }
Write-Host 'all tests passed' -ForegroundColor Green
