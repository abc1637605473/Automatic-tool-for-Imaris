[CmdletBinding()]
param([int]$Port = 8765, [switch]$NoBrowser)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Tool-Loopback.ps1')
$roiRoot = $PSScriptRoot
foreach ($roiRelative in @('runtime\temp','runtime\pip-cache','runtime\registry_backup','logs','data','work','results')) {
    New-Item -ItemType Directory -Path (Join-Path $roiRoot $roiRelative) -Force | Out-Null
}
try {
    Get-ChildItem -LiteralPath $roiRoot -File -ErrorAction SilentlyContinue |
        Where-Object { $_.Extension -in @('.ps1', '.cmd', '.bat') } |
        Unblock-File -ErrorAction SilentlyContinue
} catch { }
$unblockStamp = Join-Path $roiRoot 'runtime\.unblocked'
if (-not (Test-Path -LiteralPath $unblockStamp)) {
    try {
        $unblockErrors = @()
        Get-ChildItem -LiteralPath $roiRoot -Recurse -File -ErrorAction SilentlyContinue |
            Unblock-File -ErrorAction SilentlyContinue -ErrorVariable +unblockErrors
        if ($unblockErrors.Count -eq 0) {
            Set-Content -LiteralPath $unblockStamp -Value (Get-Date -Format 'o') -Encoding UTF8 -ErrorAction SilentlyContinue
        }
    } catch { }
}
$roiPrevious = @{}
foreach ($roiKey in @('TEMP','TMP','PIP_CACHE_DIR','PYTHONDONTWRITEBYTECODE')) {
    $roiPrevious[$roiKey] = [Environment]::GetEnvironmentVariable($roiKey, 'Process')
}
try {
    $env:TEMP = Join-Path $roiRoot 'runtime\temp'
    $env:TMP = $env:TEMP
    $env:PIP_CACHE_DIR = Join-Path $roiRoot 'runtime\pip-cache'
    $env:PYTHONDONTWRITEBYTECODE = '1'
    $roiEmbedded = Join-Path $roiRoot 'runtime\python313\python.exe'
    if (Test-Path -LiteralPath $roiEmbedded) {
        $roiPython = $roiEmbedded
    }
    else {
        try { $roiPython = ([string](& py -3.13 -c 'import sys; print(sys.executable)' 2>$null)).Trim() } catch { $roiPython = '' }
    }
    if (-not $roiPython -or -not (Test-Path -LiteralPath $roiPython)) {
        throw '未找到内置便携 Python 3.13（runtime\python313\python.exe），且系统 py -3.13 不可用；请重新解压完整便携包或检查 runtime 目录。'
    }
    Push-Location -LiteralPath $roiRoot
    try {
        $null = & $roiPython -B -X utf8 (Join-Path $roiRoot 'engine\local_env.py')
        & $roiPython -B -c 'import core, nd2, openpyxl'
    }
    finally { Pop-Location }
    if ($LASTEXITCODE -ne 0) { throw '运行依赖不完整或损坏（core / nd2 / openpyxl 导入失败），请重新解压完整便携包后重试。' }
    function Test-SameDirectoryPath {
        param([string]$Left, [string]$Right)
        if ([string]::IsNullOrWhiteSpace($Left) -or [string]::IsNullOrWhiteSpace($Right)) { return $false }
        $normL = $Left.Trim().TrimEnd('\', '/')
        $normR = $Right.Trim().TrimEnd('\', '/')
        if ([string]::Equals($normL, $normR, [System.StringComparison]::OrdinalIgnoreCase)) { return $true }
        try {
            $res = & $roiPython -B -c 'import os, sys; print("1" if os.path.samefile(sys.argv[1], sys.argv[2]) else "0")' $normL $normR 2>$null
            if ($LASTEXITCODE -eq 0 -and ($res -join '').Trim() -eq '1') { return $true }
        } catch { }
        return $false
    }
    $roiServerFile = Join-Path $roiRoot 'runtime\server.json'
    $roiRunning = $false
    if (Test-Path -LiteralPath $roiServerFile) {
        try {
            $roiInfo = Get-Content -LiteralPath $roiServerFile -Raw -Encoding UTF8 | ConvertFrom-Json
            $roiProbe = Invoke-ToolLoopback -Port $roiInfo.port -TimeoutSec 2
            if (Test-SameDirectoryPath -Left $roiProbe.root -Right $roiRoot) {
                $roiRunning = $true
                $Port = [int]$roiInfo.port
            }
        } catch { }
    }
    if (-not $roiRunning) {
        $chosenPort = $null
        for ($candidate = $Port; $candidate -lt ($Port + 20); $candidate++) {
            $listener = $null
            try {
                $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $candidate)
                $listener.Start()
                $chosenPort = $candidate
                break
            }
            catch { }
            finally { if ($listener) { $listener.Stop() } }
        }
        if (-not $chosenPort) { throw "在端口 $Port 附近未找到可用的本机 TCP 端口，请关闭占用端口的程序后重试。" }
        $Port = $chosenPort
        $roiProcess = Start-Process -FilePath $roiPython -ArgumentList @('-B','-X','utf8','app.py','--port',"$Port") -WorkingDirectory $roiRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $roiRoot 'logs\stdout.log') -RedirectStandardError (Join-Path $roiRoot 'logs\stderr.log')
        $roiReady = $false
        for ($roiAttempt=0; $roiAttempt -lt 60; $roiAttempt++) {
            Start-Sleep -Milliseconds 250
            if ($roiProcess.HasExited) { throw '本地服务启动后意外退出，请查看 logs\stderr.log 排查原因。' }
            try {
                $roiProbe = Invoke-ToolLoopback -Port $Port -TimeoutSec 1
                if (Test-SameDirectoryPath -Left $roiProbe.root -Right $roiRoot) { $roiReady = $true; break }
            } catch { }
        }
        if (-not $roiReady) {
            if (-not $roiProcess.HasExited) { $roiProcess.Kill(); $null = $roiProcess.WaitForExit(3000) }
            throw '本地服务启动超时或目录校验未通过，请检查本机端口与 logs 日志。'
        }
    }
    $roiUrl = "http://127.0.0.1:$Port/"
    if (-not $NoBrowser) { Start-Process $roiUrl | Out-Null }
    Write-Output $roiUrl
}
finally {
    foreach ($roiKey in $roiPrevious.Keys) {
        [Environment]::SetEnvironmentVariable($roiKey, $roiPrevious[$roiKey], 'Process')
    }
}
