[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
try { Get-ChildItem -LiteralPath $PSScriptRoot -File -ErrorAction SilentlyContinue | Where-Object { $_.Extension -in @('.ps1', '.cmd') } | Unblock-File -ErrorAction SilentlyContinue } catch { }
$pyModern = Join-Path $PSScriptRoot 'runtime\python313\python.exe'
if (-not (Test-Path -LiteralPath $pyModern)) {
    try { $pyModern = ([string](& py -3.13 -c 'import sys; print(sys.executable)' 2>$null)).Trim() } catch { $pyModern = '' }
}
function Test-SameDirectoryPath {
    param([string]$Left, [string]$Right)
    if ([string]::IsNullOrWhiteSpace($Left) -or [string]::IsNullOrWhiteSpace($Right)) { return $false }
    $normL = $Left.Trim().TrimEnd('\', '/')
    $normR = $Right.Trim().TrimEnd('\', '/')
    if ([string]::Equals($normL, $normR, [System.StringComparison]::OrdinalIgnoreCase)) { return $true }
    if ($pyModern -and (Test-Path -LiteralPath $pyModern)) {
        try {
            $res = & $pyModern -B -c 'import os, sys; print("1" if os.path.samefile(sys.argv[1], sys.argv[2]) else "0")' $normL $normR 2>$null
            if ($LASTEXITCODE -eq 0 -and ($res -join '').Trim() -eq '1') { return $true }
        } catch { }
    }
    return $false
}
$roiState = Join-Path $PSScriptRoot 'runtime\server.json'
if (-not (Test-Path -LiteralPath $roiState)) { Write-Output '未找到正在运行的本地服务记录（runtime\server.json）。'; return }
$roiInfo = Get-Content -LiteralPath $roiState -Raw -Encoding UTF8 | ConvertFrom-Json
try { $roiProbe = Invoke-RestMethod -Uri ($roiInfo.url + 'api/state') -TimeoutSec 2 }
catch { Write-Output '本地服务未响应，无需停止进程。'; return }
if ((-not (Test-SameDirectoryPath -Left $roiInfo.root -Right $PSScriptRoot)) -or (-not (Test-SameDirectoryPath -Left $roiProbe.root -Right $PSScriptRoot))) {
    throw '检测到端口上的服务不属于当前工具目录，已拒绝停止。'
}
$null = Invoke-RestMethod -Uri ($roiInfo.url + 'api/shutdown') -Method Post -ContentType 'application/json' -Body '{}' -TimeoutSec 3
if (-not (Get-Process -Name Imaris -ErrorAction SilentlyContinue)) {
    if ($pyModern -and (Test-Path -LiteralPath $pyModern)) {
        & $pyModern -B -c "import sys; sys.path.insert(0, sys.argv[1]); from engine import native_paths; native_paths.release_alias()" $PSScriptRoot | Out-Null
    }
}
Write-Output '已安全停止本地选区服务，选区数据保留在 data\project.json。'
