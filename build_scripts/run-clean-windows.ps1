$ErrorActionPreference = 'Stop'
$work = Join-Path $env:LOCALAPPDATA 'RBTenderCleanQA'
$share = '\\host.lan\Data'
New-Item -ItemType Directory -Path $work | Out-Null
$status = 'failed'
try {
    $currentSession = (Get-Process -Id $PID).SessionId
    $deadline = [DateTime]::UtcNow.AddMinutes(5)
    while (!(Get-Process explorer -ErrorAction SilentlyContinue | Where-Object SessionId -eq $currentSession)) {
        if ([DateTime]::UtcNow -gt $deadline) { throw 'No interactive Windows desktop.' }
        Start-Sleep -Seconds 2
    }

    $os = Get-CimInstance Win32_OperatingSystem
    $cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
    if ($os.Caption -notmatch 'Windows 11' -or $os.ProductType -ne 1 -or $cpu.Architecture -ne 9 -or
        -not [Environment]::Is64BitProcess -or $currentSession -eq 0) { throw 'Expected interactive Windows 11 x86-64.' }
    $setup = Join-Path $PSScriptRoot 'Setup.exe'
    $sha = (Get-FileHash -LiteralPath $setup -Algorithm SHA256).Hash
    if ($sha -ne (Get-Content -Raw (Join-Path $PSScriptRoot 'setup.sha256')).Trim()) {
        throw 'The guest installer does not match the build artifact.'
    }
    $pythonStore = @(Get-AppxPackage | Where-Object { $_.Name -match '^PythonSoftwareFoundation\.' })
    $pythonFiles = @(Get-Item 'C:\Python*\python.exe',"$env:LOCALAPPDATA\Programs\Python\*\python.exe",
        "$env:ProgramFiles\Python*\python.exe","${env:ProgramFiles(x86)}\Python*\python.exe" -ErrorAction SilentlyContinue)
    if ($pythonStore.Count -or $pythonFiles.Count) { throw 'Found installed Python files or Microsoft Store packages.' }

    [ordered]@{
        system = $os.Caption
        architecture = 'x86-64'
        build = "$($os.BuildNumber).$((Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion').UBR)"
        python_store_count = $pythonStore.Count
        python_files_count = $pythonFiles.Count
        installer_sha256 = $sha
    } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $work 'preflight.json') -Encoding UTF8
    & (Join-Path $PSScriptRoot 'test_installer.ps1') -Setup $setup -ReportDirectory $work -RequireNoPython `
        -RuntimeTimeoutSeconds 900 -ShortcutTimeoutSeconds 360
    $status = 'passed'
} catch {
    ($_ | Out-String) | Set-Content -LiteralPath (Join-Path $work 'failure.txt') -Encoding UTF8
} finally {
    $deadline = [DateTime]::UtcNow.AddMinutes(5)
    while (!(Test-Path -LiteralPath $share)) {
        if ([DateTime]::UtcNow -gt $deadline) { throw "Evidence share unavailable: $share" }
        Start-Sleep -Seconds 2
    }
    Get-ChildItem -LiteralPath $work -File | Copy-Item -Destination $share
    Set-Content -LiteralPath (Join-Path $share 'completed.tmp') -Value $status -Encoding ASCII
    Rename-Item -LiteralPath (Join-Path $share 'completed.tmp') -NewName 'completed.txt'
}
