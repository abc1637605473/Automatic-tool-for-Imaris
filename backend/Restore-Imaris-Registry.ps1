[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
try { Get-ChildItem -LiteralPath $PSScriptRoot -File -ErrorAction SilentlyContinue | Where-Object { $_.Extension -in @('.ps1', '.cmd') } | Unblock-File -ErrorAction SilentlyContinue } catch { }
$imarisWorkspace = $PSScriptRoot
$imarisBackup = Join-Path $imarisWorkspace 'runtime\registry_backup\imaris_registry_before.json'
if (-not (Test-Path -LiteralPath $imarisBackup)) {
    $imarisBackup = Join-Path $imarisWorkspace 'logs\imaris_registry_before.json'
}
if (-not (Test-Path -LiteralPath $imarisBackup)) {
    Write-Output '未找到 Imaris 注册表原始备份文件，当前设置未作任何更改。'
    return
}
if (Get-Process -Name Imaris -ErrorAction SilentlyContinue) {
    throw '请先关闭 Imaris 主程序，再还原原有的 Imaris 缓存设置。'
}
$items = Get-Content -LiteralPath $imarisBackup -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($item in $items) {
    if ($item.Kind -in @('Missing', 'KeyMissing')) {
        if (Test-Path -LiteralPath $item.Key) {
            Remove-ItemProperty -LiteralPath $item.Key -Name $item.Name -ErrorAction SilentlyContinue
        }
    }
    else {
        if (-not (Test-Path -LiteralPath $item.Key)) {
            New-Item -Path $item.Key -Force | Out-Null
        }
        if ($item.Kind -in @('String', 'ExpandString')) {
            Set-ItemProperty -LiteralPath $item.Key -Name $item.Name -Value ([string]$item.Value) -Type $item.Kind
        } elseif ($item.Kind -in @('DWord', 'QWord')) {
            Set-ItemProperty -LiteralPath $item.Key -Name $item.Name -Value ([int64]$item.Value) -Type $item.Kind
        } else {
            Set-ItemProperty -LiteralPath $item.Key -Name $item.Name -Value $item.Value
        }
    }
}
$pyModern = Join-Path $imarisWorkspace 'runtime\python313\python.exe'
if (-not (Test-Path -LiteralPath $pyModern)) {
    try { $pyModern = ([string](& py -3.13 -c 'import sys; print(sys.executable)' 2>$null)).Trim() } catch { $pyModern = '' }
}
if ($pyModern -and (Test-Path -LiteralPath $pyModern)) {
    try { $null = & $pyModern -B -X utf8 (Join-Path $imarisWorkspace 'engine\native_paths.py') --release } catch { }
}
Write-Output '已将 Imaris 10.1 缓存、内存与临时目录注册表恢复为使用本工具前的原始设置。'
