[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Tool-Loopback.ps1')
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
try { $roiInfo = Get-Content -LiteralPath $roiState -Raw -Encoding UTF8 | ConvertFrom-Json }
catch { Write-Warning '本地服务记录无法读取，已保留目录联接。'; return }
if (-not (Test-SameDirectoryPath -Left $roiInfo.root -Right $PSScriptRoot)) {
    throw '服务记录不属于当前工具目录，已拒绝停止。'
}
$roiProbe = $null
try { $roiProbe = Invoke-ToolLoopback -Port $roiInfo.port -TimeoutSec 2 }
catch {
    # A stopped service leaves its record behind. Allow cleanup after its process exits.
    $roiPid = 0
    if ((-not [int]::TryParse([string]$roiInfo.pid, [ref]$roiPid)) -or $roiPid -le 0 -or
        (Get-Process -Id $roiPid -ErrorAction SilentlyContinue)) {
        Write-Output '本地服务未响应，暂时保留目录联接。'
        return
    }
}
if ($roiProbe) {
    if (-not (Test-SameDirectoryPath -Left $roiProbe.root -Right $PSScriptRoot)) {
        throw '检测到端口上的服务不属于当前工具目录，已拒绝停止。'
    }
    $null = Invoke-ToolLoopback -Port $roiInfo.port -Route shutdown -TimeoutSec 3
    $service = Get-Process -Id ([int]$roiInfo.pid) -ErrorAction SilentlyContinue
    if ($service -and -not $service.WaitForExit(4000)) {
        Write-Warning '本地服务仍在退出，已保留目录联接。'
        return
    }
}
if (-not (Get-Process -Name Imaris -ErrorAction SilentlyContinue)) {
    if ($pyModern -and (Test-Path -LiteralPath $pyModern)) {
        $aliasReport = & $pyModern -B -c "import json, sys; sys.path.insert(0, sys.argv[1]); from engine import native_paths; print(json.dumps(native_paths.release_alias()))" $PSScriptRoot
        if ($LASTEXITCODE -ne 0) {
            Write-Warning '无法确认目录联接已清理。请在恢复 Imaris 缓存设置后再次运行停止脚本。'
        } elseif (($aliasReport | ConvertFrom-Json).retained) {
            Write-Warning '目录联接已保留。若 Imaris 缓存仍使用此联接，请先恢复原缓存设置，再运行停止脚本。'
        }
    }
}
Write-Output '已安全停止本地选区服务，选区数据保留在 data\project.json。'
