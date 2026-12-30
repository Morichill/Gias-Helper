[CmdletBinding()]
param(
    [string] $Setup,
    [string] $ReportDirectory,
    [switch] $RequireNoPython,
    [ValidateRange(1, 1800)] [int] $RuntimeTimeoutSeconds = 150,
    [ValidateRange(1, 600)] [int] $ShortcutTimeoutSeconds = 35
)

$ErrorActionPreference = 'Stop'
if (-not $Setup) { $Setup = Join-Path $PSScriptRoot '..\dist\installer\Setup.exe' }
$existing = @(
    'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{A04EDE97-DA4D-4664-AD80-EBA1FFDB95DB}_is1',
    'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{A04EDE97-DA4D-4664-AD80-EBA1FFDB95DB}_is1'
)
if ($existing | Where-Object { Test-Path -LiteralPath $_ }) {
    throw 'На этой учётной записи уже установлен RB Tender Monitor. Для теста используйте отдельную Windows или учётную запись.'
}
$detectedPython = @(
    Get-Command python.exe,python3.exe,py.exe -All -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -notmatch '\\Microsoft\\WindowsApps\\' } |
        Select-Object -ExpandProperty Source -Unique
)
$pythonRegistry = @(Get-ChildItem 'HKLM:\Software\Python','HKCU:\Software\Python','HKLM:\Software\WOW6432Node\Python' -ErrorAction SilentlyContinue)
if ($RequireNoPython -and ($detectedPython.Count -or $pythonRegistry.Count)) {
    throw 'В системе найден Python. Для этой проверки используйте чистую Windows.'
}
$setupPath = (Resolve-Path -LiteralPath $Setup).Path
if (-not $ReportDirectory) {
    $ReportDirectory = Join-Path $env:TEMP ('rb-installer-test-' + [guid]::NewGuid().ToString('N'))
}
New-Item -ItemType Directory -Force -Path $ReportDirectory | Out-Null
$ReportDirectory = (Resolve-Path -LiteralPath $ReportDirectory).Path
$appDir = Join-Path $ReportDirectory 'program'
$smokeFile = Join-Path $ReportDirectory 'runtime.json'
$installLog = Join-Path $ReportDirectory 'install.log'
$uninstallLog = Join-Path $ReportDirectory 'uninstall.log'

$original = @{
    Path = $env:Path; PYTHONHOME = $env:PYTHONHOME; PYTHONPATH = $env:PYTHONPATH;
    RB_TENDER_HOME = $env:RB_TENDER_HOME; PLAYWRIGHT_BROWSERS_PATH = $env:PLAYWRIGHT_BROWSERS_PATH
}
try {
    $env:Path = "$env:windir\System32;$env:windir;$env:windir\System32\WindowsPowerShell\v1.0"
    $env:PYTHONHOME = $null
    $env:PYTHONPATH = $null
    $env:RB_TENDER_HOME = Join-Path $ReportDirectory 'data'
    $env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $ReportDirectory 'absent-browser-cache'
    $install = Start-Process -FilePath $setupPath -WindowStyle Hidden -Wait -PassThru -ArgumentList @(
        '/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/TASKS=desktopicon',"/DIR=""$appDir""","/LOG=""$installLog""")
    if ($install.ExitCode -ne 0) { throw "Setup.exe exit code $($install.ExitCode)" }

    $shell = New-Object -ComObject WScript.Shell
    $program = Join-Path $appDir 'RBTenderMonitor.exe'
    $desktopLink = Join-Path ($shell.SpecialFolders.Item('Desktop')) 'RB Tender Monitor.lnk'
    $menuLink = Join-Path ($shell.SpecialFolders.Item('Programs')) 'RB Tender Monitor.lnk'
    foreach ($link in @($desktopLink,$menuLink)) {
        if (-not (Test-Path -LiteralPath $link) -or $shell.CreateShortcut($link).TargetPath -ne $program) {
            throw "Ярлык отсутствует или указывает не на установленный файл. $link"
        }
    }

    $smoke = Start-Process -FilePath $program -WindowStyle Hidden -PassThru -ArgumentList @('--smoke-test',"""$smokeFile""")
    if (-not $smoke.WaitForExit($RuntimeTimeoutSeconds * 1000)) {
        Stop-Process -Id $smoke.Id -ErrorAction SilentlyContinue
        throw 'Таймаут проверки установленной программы.'
    }
    if ($smoke.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $smokeFile)) {
        throw "Автономная проверка не прошла. $smokeFile"
    }
    $result = Get-Content -LiteralPath $smokeFile -Raw -Encoding UTF8 | ConvertFrom-Json
    if (-not $result.frozen -or $result.tabs -ne 7 -or $result.schema -ne '0005' -or
        -not $result.chromium -or -not $result.seller -or -not $result.buyer -or
        -not $result.portfolio -or -not $result.purchase_spec -or -not $result.procurement_price) {
        throw 'Не подтверждены все компоненты приложения.'
    }

    $gui = Start-Process -FilePath $desktopLink -PassThru
    try {
        $limit = [datetime]::UtcNow.AddSeconds($ShortcutTimeoutSeconds)
        do {
            Start-Sleep -Milliseconds 250
            $window = Get-Process -ErrorAction SilentlyContinue -Name RBTenderMonitor |
                Where-Object { $_.Path -eq $program -and $_.MainWindowTitle -eq 'RB Tender Monitor' } |
                Select-Object -First 1
        } until ($window -or [datetime]::UtcNow -gt $limit)
        if (-not $window) { throw 'Ярлык не открыл окно приложения.' }
    } finally {
        if ($window) { Stop-Process -Id $window.Id -ErrorAction SilentlyContinue }
    }

    $uninstaller = Get-ChildItem -LiteralPath $appDir -Filter 'unins*.exe' | Select-Object -First 1
    $uninstall = Start-Process -FilePath $uninstaller.FullName -WindowStyle Hidden -Wait -PassThru -ArgumentList @(
        '/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART',"/LOG=""$uninstallLog""")
    if ($uninstall.ExitCode -ne 0 -or (Test-Path -LiteralPath $program) -or
        (Test-Path -LiteralPath $desktopLink) -or (Test-Path -LiteralPath $menuLink) -or
        ($existing | Where-Object { Test-Path -LiteralPath $_ })) {
        throw 'Не подтверждено удаление приложения и ярлыка.'
    }

    $system = Get-CimInstance Win32_OperatingSystem
    [ordered]@{
        system = $system.Caption
        windows_version = $system.Version
        installer_sha256 = (Get-FileHash -LiteralPath $setupPath -Algorithm SHA256).Hash
        python_preflight_clear = ($detectedPython.Count -eq 0 -and $pythonRegistry.Count -eq 0)
        python_excluded_from_path = $true
        installation = 'passed'
        desktop_shortcut = 'passed'
        start_menu_shortcut = 'passed'
        launch_from_shortcut = 'passed'
        uninstall = 'passed'
        runtime = $result
    } | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $ReportDirectory 'verification.json') -Encoding utf8
    Get-Content -LiteralPath (Join-Path $ReportDirectory 'verification.json')
} finally {
    $env:Path = $original.Path
    $env:PYTHONHOME = $original.PYTHONHOME
    $env:PYTHONPATH = $original.PYTHONPATH
    $env:RB_TENDER_HOME = $original.RB_TENDER_HOME
    $env:PLAYWRIGHT_BROWSERS_PATH = $original.PLAYWRIGHT_BROWSERS_PATH
}
