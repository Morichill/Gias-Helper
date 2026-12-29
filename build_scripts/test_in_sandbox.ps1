[CmdletBinding()]
param(
    [string] $Setup,
    [string] $ReportDirectory
)

$ErrorActionPreference = 'Stop'
if (-not $Setup) { $Setup = Join-Path $PSScriptRoot '..\dist\installer\Setup.exe' }
if (-not $ReportDirectory) { $ReportDirectory = Join-Path $PSScriptRoot '..\dist\sandbox-verification' }
$feature = Get-CimInstance Win32_OptionalFeature -Filter "Name='Containers-DisposableClientVM'"
if ($feature.InstallState -ne 1) {
    throw 'Windows Sandbox отключена. Тест требует включённой функции Windows Sandbox.'
}

$setupFile = (Resolve-Path -LiteralPath $Setup).Path
$staging = Join-Path $env:TEMP ('rb-sandbox-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force -Path $staging, $ReportDirectory | Out-Null
$ReportDirectory = (Resolve-Path -LiteralPath $ReportDirectory).Path
Copy-Item -LiteralPath $setupFile -Destination (Join-Path $staging 'Setup.exe')
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'test_installer.ps1') -Destination $staging
@'
$ErrorActionPreference = 'Stop'
$work = Join-Path $env:TEMP 'rb-clean-test'
try {
    & 'C:\Release\test_installer.ps1' -Setup 'C:\Release\Setup.exe' -ReportDirectory $work -RequireNoPython *> 'C:\Results\console.log'
} catch {
    $_ | Out-String | Set-Content -LiteralPath 'C:\Results\failure.txt' -Encoding UTF8
} finally {
    foreach ($name in @('verification.json','runtime.json','install.log','uninstall.log')) {
        $file = Join-Path $work $name
        if (Test-Path -LiteralPath $file) { Copy-Item -LiteralPath $file -Destination 'C:\Results' }
    }
}
'@ | Set-Content -LiteralPath (Join-Path $staging 'run.ps1') -Encoding UTF8

$inputPath = [System.Security.SecurityElement]::Escape($staging)
$resultPath = [System.Security.SecurityElement]::Escape($ReportDirectory)
@"
<Configuration>
  <Networking>Disable</Networking>
  <MappedFolders>
    <MappedFolder><HostFolder>$inputPath</HostFolder><SandboxFolder>C:\Release</SandboxFolder><ReadOnly>true</ReadOnly></MappedFolder>
    <MappedFolder><HostFolder>$resultPath</HostFolder><SandboxFolder>C:\Results</SandboxFolder><ReadOnly>false</ReadOnly></MappedFolder>
  </MappedFolders>
  <LogonCommand>
    <Command>powershell.exe -NoProfile -ExecutionPolicy Bypass -File C:\Release\run.ps1</Command>
  </LogonCommand>
</Configuration>
"@ | Set-Content -LiteralPath (Join-Path $staging 'RB Tender Monitor.wsb') -Encoding UTF8

Start-Process -FilePath (Join-Path $staging 'RB Tender Monitor.wsb')
Write-Output "Отчёт будет записан в $ReportDirectory"
