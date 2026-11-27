[CmdletBinding()]
param([switch]$ConfigureOnly, [switch]$NewInstance)
$ErrorActionPreference = 'Stop'
try { Get-ChildItem -LiteralPath $PSScriptRoot -File -ErrorAction SilentlyContinue | Where-Object { $_.Extension -in @('.ps1', '.cmd') } | Unblock-File -ErrorAction SilentlyContinue } catch { }
$imarisWorkspace = $PSScriptRoot
$pyModern = Join-Path $imarisWorkspace 'runtime\python313\python.exe'
if (-not (Test-Path -LiteralPath $pyModern)) {
    try { $pyModern = ([string](& py -3.13 -c 'import sys; print(sys.executable)' 2>$null)).Trim() } catch { $pyModern = '' }
}
if (-not $pyModern -or -not (Test-Path -LiteralPath $pyModern)) {
    throw '未找到内置便携 Python 3.13（runtime\python313\python.exe），且系统 py -3.13 不可用；请重新解压完整便携包或安装 Python 3.13。'
}
try { $null = & $pyModern -B -X utf8 (Join-Path $imarisWorkspace 'engine\native_paths.py') } catch { }
$null = & $pyModern -B -X utf8 (Join-Path $imarisWorkspace 'engine\local_env.py')
$imarisLocal = Get-Content -LiteralPath (Join-Path $imarisWorkspace 'workspace_config.json') -Raw -Encoding UTF8 | ConvertFrom-Json
if (-not $imarisLocal.imaris_install -or -not (Test-Path -LiteralPath (Join-Path $imarisLocal.imaris_install 'Imaris.exe'))) {
    throw '[E_IMARIS_PATH] 未找到有效的 Imaris 10.1 安装目录，请先在统计页面的环境与校准面板中选择 Imaris 安装路径。'
}
function Get-ImarisNativePath([string]$Path) {
    if ($imarisLocal.native_alias -and (Test-Path -LiteralPath $imarisLocal.native_alias)) {
        $imarisFull = [IO.Path]::GetFullPath($Path)
        if (($imarisFull -ne $imarisWorkspace) -and (-not $imarisFull.StartsWith($imarisWorkspace + '\', [StringComparison]::OrdinalIgnoreCase))) { throw '[E_IMARIS_PATH_OOB] 缓存路径超出当前工具目录范围。' }
        $rel = $imarisFull.Substring($imarisWorkspace.Length).TrimStart('\')
        if ($rel) { return (Join-Path $imarisLocal.native_alias $rel) }
        return $imarisLocal.native_alias
    }
    return $Path
}
if ((Get-Process -Name Imaris -ErrorAction SilentlyContinue) -and -not $NewInstance) {
    throw '[E_IMARIS_RUNNING] 请先正常关闭已打开的 Imaris 主程序，再应用项目缓存配置（工具不会强制结束现有 Imaris 会话）。'
}
$totalRamMb = 16384
try {
    $cs = Get-CimInstance -ClassName Win32_ComputerSystem -ErrorAction Stop
    if ($cs -and $cs.TotalPhysicalMemory) { $totalRamMb = [int][math]::Round($cs.TotalPhysicalMemory / 1MB) }
} catch { }
$dataCacheMb = if ($totalRamMb -le 10752) { '1024' } else { '1536' }
$texCacheMb = if ($totalRamMb -le 10752) { '512' } else { '1024' }
$imarisPathSettings = @(
    @{ Key = 'HKCU:\Software\Bitplane\Imaris x64 10.1\DataBlockCaching'; Name = 'FilePath'; Value = (Get-ImarisNativePath $imarisLocal.imaris_data_cache) },
    @{ Key = 'HKCU:\Software\Bitplane\Imaris x64 10.1\Files'; Name = 'TemporaryPath'; Value = (Get-ImarisNativePath $imarisLocal.temp) },
    @{ Key = 'HKCU:\Software\Bitplane\Imaris x64 10.1\DataManagementSystem'; Name = 'CacheLocation'; Value = (Get-ImarisNativePath $imarisLocal.imaris_arena_cache) }
)
$imarisMemorySettings = @(
    @{ Key = 'HKCU:\Software\Bitplane\Imaris x64 10.1\DataBlockCaching'; Name = 'DataCacheSize'; Value = $dataCacheMb },
    @{ Key = 'HKCU:\Software\Bitplane\Imaris x64 10.1\Graphics'; Name = 'TextureCacheSize'; Value = $texCacheMb },
    @{ Key = 'HKCU:\Software\Bitplane\Imaris x64 10.1\Graphics'; Name = 'HistorySize'; Value = '0' },
    @{ Key = 'HKCU:\Software\Bitplane\Imaris x64 10.1\bpSurfacesModelViewer'; Name = '3DPreviewMemoryLimitMB'; Value = '512' }
)
$imarisSettings = $imarisPathSettings + $imarisMemorySettings
function Read-ImarisRegBackupItem($setting) {
    if (Test-Path -LiteralPath $setting.Key) {
        $imarisKey = Get-Item -LiteralPath $setting.Key
        $val = $imarisKey.GetValue($setting.Name, $null)
        $kind = if ($null -ne $val) { $imarisKey.GetValueKind($setting.Name).ToString() } else { 'Missing' }
    } else {
        $val = $null
        $kind = 'KeyMissing'
    }
    [pscustomobject]@{
        Key = $setting.Key
        Name = $setting.Name
        Value = $val
        Kind = $kind
    }
}
$imarisBackup = Join-Path $imarisWorkspace 'runtime\registry_backup\imaris_registry_before.json'
$legacyBackup = Join-Path $imarisWorkspace 'logs\imaris_registry_before.json'
if ((-not (Test-Path -LiteralPath $imarisBackup)) -and (Test-Path -LiteralPath $legacyBackup)) {
    New-Item -ItemType Directory -Path (Split-Path -Path $imarisBackup -Parent) -Force | Out-Null
    Copy-Item -LiteralPath $legacyBackup -Destination $imarisBackup -Force
}
if (Test-Path -LiteralPath $imarisBackup) {
    $rawExisting = Get-Content -LiteralPath $imarisBackup -Raw -Encoding UTF8 | ConvertFrom-Json
    $existingItems = [System.Collections.ArrayList]@($rawExisting)
    $knownKeys = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
    foreach ($it in $existingItems) {
        $null = $knownKeys.Add("$($it.Key)|$($it.Name)")
    }
    $backupUpdated = $false
    foreach ($s in $imarisSettings) {
        $sig = "$($s.Key)|$($s.Name)"
        if (-not $knownKeys.Contains($sig)) {
            $null = $existingItems.Add((Read-ImarisRegBackupItem $s))
            $null = $knownKeys.Add($sig)
            $backupUpdated = $true
        }
    }
    if ($backupUpdated) {
        New-Item -ItemType Directory -Path (Split-Path -Path $imarisBackup -Parent) -Force | Out-Null
        @($existingItems) | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $imarisBackup -Encoding UTF8
    }
}
else {
    $toolControlledValues = @($imarisPathSettings | ForEach-Object { [string]$_.Value })
    $imarisPathPrev = foreach ($s in $imarisPathSettings) { Read-ImarisRegBackupItem $s }
    $alreadyControlled = $false
    foreach ($p in $imarisPathPrev) {
        if ($p.Value -and ($toolControlledValues -contains [string]$p.Value -or ([string]$p.Value).StartsWith($imarisWorkspace, [StringComparison]::OrdinalIgnoreCase))) {
            $alreadyControlled = $true
        }
    }
    $backupList = if ($alreadyControlled) {
        foreach ($s in $imarisMemorySettings) { Read-ImarisRegBackupItem $s }
    } else {
        foreach ($s in $imarisSettings) { Read-ImarisRegBackupItem $s }
    }
    New-Item -ItemType Directory -Path (Split-Path -Path $imarisBackup -Parent) -Force | Out-Null
    @($backupList) | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $imarisBackup -Encoding UTF8
}
foreach ($imarisFolder in @($imarisLocal.temp, $imarisLocal.pip_cache, $imarisLocal.results,
                           $imarisLocal.imaris_data_cache, $imarisLocal.imaris_arena_cache)) {
    $imarisAbsolute = [IO.Path]::GetFullPath($imarisFolder)
    if (-not $imarisAbsolute.StartsWith($imarisWorkspace + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
        throw "[E_WORKSPACE_OOB] 项目缓存路径超出当前工具目录范围：$imarisAbsolute"
    }
    New-Item -ItemType Directory -Path $imarisAbsolute -Force | Out-Null
}
foreach ($imarisSetting in $imarisSettings) {
    if (-not (Test-Path -LiteralPath $imarisSetting.Key)) {
        New-Item -Path $imarisSetting.Key -Force | Out-Null
    }
    $valStr = [string]$imarisSetting.Value
    Set-ItemProperty -LiteralPath $imarisSetting.Key -Name $imarisSetting.Name -Value $valStr -Type String
    if (([string](Get-ItemPropertyValue -LiteralPath $imarisSetting.Key -Name $imarisSetting.Name)) -ne $valStr) {
        throw "[E_IMARIS_REG] Imaris 注册表配置未能持久写入：$($imarisSetting.Name)"
    }
}
if ($ConfigureOnly) { return }
$imarisOldEnvironment = @{}
foreach ($imarisVariable in @('TEMP', 'TMP', 'PIP_CACHE_DIR', 'PATH')) {
    $imarisOldEnvironment[$imarisVariable] = [Environment]::GetEnvironmentVariable($imarisVariable, 'Process')
}
try {
    $imarisWorkDir = Get-ImarisNativePath $imarisWorkspace
    $env:TEMP = Get-ImarisNativePath $imarisLocal.temp
    $env:TMP = $env:TEMP
    $env:PIP_CACHE_DIR = $imarisLocal.pip_cache
    $env:PATH = $imarisLocal.imaris_install + ';' + $env:PATH
    if ((-not $NewInstance) -and (-not (Get-Process -Name Imaris -ErrorAction SilentlyContinue))) {
        $staleIce = Get-Process -Name ImarisServerIce -ErrorAction SilentlyContinue
        if ($staleIce) {
            $staleIce | Stop-Process -Force -ErrorAction SilentlyContinue
            Start-Sleep -Milliseconds 300
        }
    }
    if (-not (Get-Process -Name ImarisServerIce -ErrorAction SilentlyContinue)) {
        $iceExe = Join-Path $imarisLocal.imaris_install 'ImarisServerIce.exe'
        if (Test-Path -LiteralPath $iceExe) {
            Start-Process -FilePath $iceExe -ArgumentList '"default -p 4029"' -WorkingDirectory $imarisWorkDir -WindowStyle Hidden | Out-Null
        }
    }
    $imarisExe = Join-Path $imarisLocal.imaris_install 'Imaris.exe'
    $imarisProcess = Start-Process -FilePath $imarisExe -WorkingDirectory $imarisWorkDir -WindowStyle Normal -PassThru
    [pscustomobject]@{ ProcessId = $imarisProcess.Id; Workspace = $imarisWorkspace; Temp = $env:TEMP; DataCache = $imarisLocal.imaris_data_cache; ImarisInstall = $imarisLocal.imaris_install }
}
finally {
    foreach ($imarisVariable in $imarisOldEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($imarisVariable, $imarisOldEnvironment[$imarisVariable], 'Process')
    }
}
