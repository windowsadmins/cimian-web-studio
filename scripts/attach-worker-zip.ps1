<#
.SYNOPSIS
Builds the Windows worker zip on this machine and adds it to a published release.

.DESCRIPTION
Run it on Windows from a checkout of the release tag. Needs uv, pnpm, git and gh.
#>
[CmdletBinding()]
param([Parameter(Mandatory)][string]$Tag)
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location $repo

# Python packaging drops the leading zeros, so compare without them.
function Get-PlainVersion([string]$Version) { $Version -replace '(^|\.)0+(?=\d)', '$1' }

$version = (& uv version --short).Trim()
if ((Get-PlainVersion $Tag) -ne (Get-PlainVersion $version)) {
    throw "Check out $Tag first: this tree is version $version."
}
if ((& git describe --tags --exact-match) -ne $Tag) { throw "HEAD is not $Tag." }
$zip = & (Join-Path $repo 'packaging\windows\build-worker-zip.ps1') | Select-Object -Last 1
& gh release upload $Tag $zip --clobber
if ($LASTEXITCODE -ne 0) { throw 'gh release upload failed.' }
Write-Output "Attached $(Split-Path -Leaf $zip) to $Tag"
