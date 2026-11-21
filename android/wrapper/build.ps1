# Сборка APK без Gradle: aapt2 + javac + d8 + apksigner.
#
# Зачем без Gradle: на машине нет Android Studio и Gradle-дистрибутива, а SDK
# есть. Для одного WebView-экрана этого достаточно, и сборка занимает секунды.
#
# Запуск:  pwsh -File android\wrapper\build.ps1
# Результат: android\wrapper\build\dmu.apk
#
# Ключ подписи лежит вне репозитория (%LOCALAPPDATA%\Dmu\dmu.jks): пересборка
# другим ключом не встанет поверх установленного приложения.

param(
    [string]$Sdk = 'S:\Android\Sdk',
    [string]$BuildTools = '35.0.0',
    [string]$Platform = 'android-34'
)

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$out = Join-Path $root 'build'
$bt = Join-Path $Sdk "build-tools\$BuildTools"
$androidJar = Join-Path $Sdk "platforms\$Platform\android.jar"
$javac = Join-Path $env:JAVA_HOME 'bin\javac.exe'
$keytool = Join-Path $env:JAVA_HOME 'bin\keytool.exe'
$ks = Join-Path $env:LOCALAPPDATA 'Dmu\dmu.jks'
# Пароль только для локальной подписи: он не защищает сервис и не является
# секретом DMU. Настоящие пароли в сборку не попадают.
$ksPass = 'dmu-local-apk'

foreach ($tool in @($androidJar, $javac, $keytool)) {
    if (-not (Test-Path $tool)) { throw "не найдено: $tool" }
}

if (Test-Path $out) { Remove-Item -Recurse -Force $out }
New-Item -ItemType Directory -Path $out, "$out\flat", "$out\classes", "$out\gen" | Out-Null

Write-Host '=== aapt2 compile / link'
& (Join-Path $bt 'aapt2.exe') compile --dir (Join-Path $root 'res') -o "$out\flat"
if ($LASTEXITCODE -ne 0) { throw 'aapt2 compile failed' }

$flat = @(Get-ChildItem "$out\flat" -Recurse -Filter *.flat | ForEach-Object { $_.FullName })
& (Join-Path $bt 'aapt2.exe') link -o "$out\app.unsigned.apk" -I $androidJar `
    --manifest (Join-Path $root 'AndroidManifest.xml') `
    --java "$out\gen" `
    --min-sdk-version 24 --target-sdk-version 34 `
    --version-code 1 --version-name '1.0' @flat
if ($LASTEXITCODE -ne 0) { throw 'aapt2 link failed' }

Write-Host '=== javac'
$sources = @(Get-ChildItem (Join-Path $root 'src') -Recurse -Filter *.java | ForEach-Object { $_.FullName })
$rJava = @(Get-ChildItem "$out\gen" -Recurse -Filter R.java -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
& $javac -source 8 -target 8 -nowarn -classpath $androidJar -d "$out\classes" @sources @rJava 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'javac failed' }

Write-Host '=== d8'
New-Item -ItemType Directory -Force "$out\dex" | Out-Null
$classes = @(Get-ChildItem "$out\classes" -Recurse -Filter *.class | ForEach-Object { $_.FullName })
& (Join-Path $bt 'd8.bat') --lib $androidJar --min-api 24 --output "$out\dex" @classes
if ($LASTEXITCODE -ne 0) { throw 'd8 failed' }

Write-Host '=== classes.dex внутрь apk'
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [System.IO.Compression.ZipFile]::Open((Join-Path $out 'app.unsigned.apk'), 'Update')
$dex = "$out\dex\classes.dex"
$existing = $zip.GetEntry('classes.dex')
if ($existing) { $existing.Delete() }
[System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $dex, 'classes.dex') | Out-Null
$zip.Dispose()

Write-Host '=== zipalign'
& (Join-Path $bt 'zipalign.exe') -f 4 "$out\app.unsigned.apk" "$out\app.aligned.apk"
if ($LASTEXITCODE -ne 0) { throw 'zipalign failed' }

Write-Host '=== подпись'
if (-not (Test-Path $ks)) {
    New-Item -ItemType Directory -Force (Split-Path $ks) | Out-Null
    & $keytool -genkeypair -keystore $ks -alias dmu -keyalg RSA -keysize 2048 `
        -validity 10000 -storepass $ksPass -keypass $ksPass `
        -dname 'CN=Dmu, OU=Personal, O=Demer, C=RU'
    if ($LASTEXITCODE -ne 0) { throw 'keytool failed' }
}
& (Join-Path $bt 'apksigner.bat') sign --ks $ks --ks-pass "pass:$ksPass" --key-pass "pass:$ksPass" `
    --out "$out\dmu.apk" "$out\app.aligned.apk"
if ($LASTEXITCODE -ne 0) { throw 'apksigner failed' }

& (Join-Path $bt 'apksigner.bat') verify "$out\dmu.apk" | Out-Null
Write-Host "готово: $out\dmu.apk" -ForegroundColor Green
(Get-Item "$out\dmu.apk").Length
