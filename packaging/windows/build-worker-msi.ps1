<#
.SYNOPSIS
Builds the Windows worker as an MSI with cimipkg.

.DESCRIPTION
Stages the worker with build-worker-zip.ps1, then packages it with cimipkg. The
MSI carries the staged folder as a zip and runs install.ps1 from it, so the
install folder, data folder and scheduled task are those of the zip install,
and it upgrades a zip install in place. Uninstalling runs uninstall.ps1, which
keeps the data folder. Needs uv, pnpm when the web assets are not built, and
cimipkg. Writes dist\CimianWebStudioWorker-<version>-win-x64.msi.

The worker ships as a zip inside the package because cimipkg stops every
program and scheduled task under Program Files that shares a name with a
payload executable, and the worker's Python is python.exe.
#>
[CmdletBinding()]
param(
    [string]$PythonVersion = '3.14',
    [string]$Version = (Get-Date -Format 'yyyy.MM.dd.HHmm'),
    [string]$Cimipkg = 'cimipkg.exe',
    [string]$Thumbprint
)
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$work = Join-Path ([IO.Path]::GetTempPath()) "cws-msi-$([Guid]::NewGuid().ToString('N'))"
try {
    $stage = "$work\stage"
    $project = "$work\project"
    New-Item -ItemType Directory -Path "$project\payload", "$project\scripts" -Force | Out-Null
    & (Join-Path $PSScriptRoot 'build-worker-zip.ps1') -PythonVersion $PythonVersion -Stage $stage -StageOnly | Out-Null

    Compress-Archive -Path "$stage\*" -DestinationPath "$project\payload\worker.zip"

    @"
product:
  name: Cimian Web Studio Worker
  version: $Version
  developer: Windows Admins Open Source
  identifier: com.github.windowsadmins.cimian-web-studio-worker
  architecture: x64
  description: Runs the Cimian Windows tools for Cimian Web Studio
postinstall_action: none
"@ | Set-Content "$project\build-info.yaml" -Encoding UTF8

    # No install_location: cimipkg stages the payload in a temporary folder.
    @'
$unpacked = Join-Path $payloadRoot 'unpacked'
Expand-Archive -LiteralPath (Join-Path $payloadRoot 'worker.zip') -DestinationPath $unpacked -Force
try { & (Join-Path $unpacked 'install.ps1') }
catch { Write-Error $_; exit 1 }
finally { Remove-Item -Recurse -Force $unpacked -ErrorAction SilentlyContinue }
'@ | Set-Content "$project\scripts\postinstall.ps1" -Encoding UTF8
    # The installed copy of uninstall.ps1 does the work: it takes parameters, and
    # cimipkg puts its own lines above an embedded script.
    @'
& (Join-Path $env:ProgramFiles 'Cimian Web Studio Worker\uninstall.ps1')
'@ | Set-Content "$project\scripts\uninstall.ps1" -Encoding UTF8

    $options = @('--verbose', '--skip-import')
    if ($Thumbprint) { $options += @('--sign-thumbprint', $Thumbprint) }
    & $Cimipkg @options $project
    if ($LASTEXITCODE -ne 0) { throw 'cimipkg MSI build failed' }

    $msi = Get-ChildItem "$project\build\*.msi" | Select-Object -First 1
    if (-not $msi) { throw 'cimipkg produced no MSI' }
    New-Item -ItemType Directory -Force -Path (Join-Path $repo 'dist') | Out-Null
    $out = Join-Path $repo "dist\CimianWebStudioWorker-$Version-win-x64.msi"
    Move-Item $msi.FullName $out -Force
    Write-Output $out
} finally {
    Remove-Item -Recurse -Force $work -ErrorAction SilentlyContinue
}
