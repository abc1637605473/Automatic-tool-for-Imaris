[CmdletBinding()]
param(
    [string]$OutputZip,
    [string]$RuntimeSources
)

$ErrorActionPreference = 'Stop'
if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
    throw 'A Windows x64 Python 3.13 installation with pip and the py launcher is required.'
}

$releaseArgs = @()
if ($OutputZip) { $releaseArgs += @('--output', $OutputZip) }
if ($RuntimeSources) { $releaseArgs += @('--runtime-sources', $RuntimeSources) }
& py -3.13 -B -X utf8 (Join-Path $PSScriptRoot 'build_portable.py') @releaseArgs
if ($LASTEXITCODE -ne 0) { throw 'Build-Portable failed.' }
