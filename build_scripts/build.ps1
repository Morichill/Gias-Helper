[CmdletBinding()]
param(
    [string] $Python,
    [string] $Inno,
    [string] $SevenZip = (Join-Path $env:ProgramFiles '7-Zip'),
    [string] $Tesseract = (Join-Path $env:ProgramFiles 'Tesseract-OCR'),
    [ValidatePattern('^[0-9][A-Za-z0-9.+~-]*$')] [string] $Version
)

$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
if (-not $Python) { $Python = Join-Path $project '.venv-gui\Scripts\python.exe' }
if (-not $Inno) {
    $innoCandidates = @(
        (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'),
        (Join-Path $env:ProgramFiles 'Inno Setup 7\ISCC.exe')
    )
    $Inno = $innoCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    if (-not $Inno) {
        $uninstallKeys = @('HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*',
            'HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*',
            'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*')
        $Inno = Get-ItemProperty $uninstallKeys -ErrorAction SilentlyContinue |
            Where-Object { $_.DisplayName -like 'Inno Setup*' -and $_.InstallLocation } |
            ForEach-Object { Join-Path $_.InstallLocation 'ISCC.exe' } |
            Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    }
}
if (-not $Inno) { throw 'Укажите путь к ISCC.exe через -Inno.' }

function Invoke-BuildTool([string] $Executable, [string[]] $ToolArguments) {
    & $Executable @ToolArguments
    if ($LASTEXITCODE -ne 0) { throw "$Executable завершился с кодом $LASTEXITCODE" }
}

$assets = Join-Path $project 'build\stage5-assets'
$chromium = Join-Path $assets 'chromium'
$sevenZipAssets = Join-Path $assets '7zip'
$ocrAssets = Join-Path $assets 'tesseract'
$tessdata = Join-Path $ocrAssets 'tessdata'
$output = Join-Path $project 'dist\installer'
$payloadRoot = Join-Path $project 'dist\payload'
foreach ($path in @($assets,$chromium,$sevenZipAssets,$ocrAssets,$tessdata,$output,$payloadRoot)) {
    New-Item -ItemType Directory -Force -Path $path | Out-Null
}
foreach ($name in @('7z.exe','7z.dll','License.txt')) {
    Copy-Item -LiteralPath (Join-Path $SevenZip $name) -Destination $sevenZipAssets -Force
}
Copy-Item -LiteralPath (Join-Path $Tesseract 'tesseract.exe') -Destination $ocrAssets -Force
Get-ChildItem -LiteralPath $Tesseract -Filter '*.dll' -File | Copy-Item -Destination $ocrAssets -Force
Get-ChildItem -LiteralPath $Tesseract -File | Where-Object Name -Match 'license|copying|notice' | Copy-Item -Destination $ocrAssets -Force
foreach ($file in @('rus.traineddata','eng.traineddata','LICENSE')) {
    $target = Join-Path $tessdata $file
    if (-not (Test-Path -LiteralPath $target)) {
        Invoke-WebRequest "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/$file" -OutFile "$target.download"
        Move-Item -LiteralPath "$target.download" -Destination $target -Force
    }
}
@'
Chromium, distributed with Playwright, https://playwright.dev/python/docs/library
Chromium source and third-party notices, https://chromium.googlesource.com/chromium/src/
7-Zip executable and library, https://www.7-zip.org/download.html
The 7-Zip license is in 7zip/License.txt. Source code is available at the same address.
Tesseract, https://github.com/tesseract-ocr/tesseract
Windows binaries and build information, https://github.com/UB-Mannheim/tesseract/wiki
OCR language data are distributed under Apache-2.0, https://github.com/tesseract-ocr/tessdata_fast
'@ | Set-Content -LiteralPath (Join-Path $assets 'NOTICE.txt') -Encoding utf8

$oldBrowserPath = $env:PLAYWRIGHT_BROWSERS_PATH
$oldBuildAssets = $env:RB_BUILD_ASSETS
Push-Location $project
try {
    $env:PLAYWRIGHT_BROWSERS_PATH = $chromium
    $env:RB_BUILD_ASSETS = $assets
    Invoke-BuildTool $Python @('-m','playwright','install','chromium','--only-shell')
    Invoke-BuildTool $Python @('-m','PyInstaller','--noconfirm','--distpath',$payloadRoot,
        '--workpath',(Join-Path $project 'build\pyinstaller'),(Join-Path $PSScriptRoot 'build_exe.spec'))
    $payload = Join-Path $payloadRoot 'RBTenderMonitor'
    $innoArguments = @("/DPayload=$payload","/DOutput=$output")
    if ($Version) { $innoArguments += "/DAppBuildVersion=$Version" }
    Invoke-BuildTool $Inno ($innoArguments + (Join-Path $PSScriptRoot 'installer.iss'))
    Get-FileHash -LiteralPath (Join-Path $output 'Setup.exe') -Algorithm SHA256
} finally {
    $env:PLAYWRIGHT_BROWSERS_PATH = $oldBrowserPath
    $env:RB_BUILD_ASSETS = $oldBuildAssets
    Pop-Location
}
