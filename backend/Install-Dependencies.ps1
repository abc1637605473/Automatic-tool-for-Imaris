[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$roiOldTemp = $env:TEMP
$roiOldTmp = $env:TMP
$roiOldPip = $env:PIP_CACHE_DIR
try {
    $env:TEMP = Join-Path $PSScriptRoot 'runtime\temp'
    $env:TMP = $env:TEMP
    $env:PIP_CACHE_DIR = Join-Path $PSScriptRoot 'runtime\pip-cache'
    foreach ($roiFolder in @($env:TEMP,$env:PIP_CACHE_DIR,(Join-Path $PSScriptRoot 'runtime\deps'))) { New-Item -ItemType Directory -Path $roiFolder -Force | Out-Null }
    & py -3.13 -m pip install --target (Join-Path $PSScriptRoot 'runtime\deps') --requirement (Join-Path $PSScriptRoot 'requirements.txt')
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
}
finally { $env:TEMP=$roiOldTemp; $env:TMP=$roiOldTmp; $env:PIP_CACHE_DIR=$roiOldPip }
