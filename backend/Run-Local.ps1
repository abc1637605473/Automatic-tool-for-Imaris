[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Executable,
    [string]$ArgumentsFile,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$CommandArguments
)
$ErrorActionPreference = 'Stop'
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
$imarisOldEnvironment = @{}
foreach ($imarisVariable in @('TEMP', 'TMP', 'PIP_CACHE_DIR', 'PYTHONDONTWRITEBYTECODE', 'PATH')) {
    $imarisOldEnvironment[$imarisVariable] = [Environment]::GetEnvironmentVariable($imarisVariable, 'Process')
}
$imarisOriginalLocation = Get-Location
try {
    if ($ArgumentsFile) {
        $imarisArgumentPath = [IO.Path]::GetFullPath($ArgumentsFile)
        $allowedPrefixes = @($imarisWorkspace + [IO.Path]::DirectorySeparatorChar)
        foreach ($candData in @($env:MOAB2_DATA_DIR, $imarisLocal.user_data_dir)) {
            if ($candData -and ([string]$candData).Trim()) {
                try {
                    $fullData = [IO.Path]::GetFullPath(([string]$candData).Trim()).TrimEnd('\')
                    if ($fullData -and ($fullData -ne [IO.Path]::GetPathRoot($fullData).TrimEnd('\'))) {
                        $allowedPrefixes += ($fullData + [IO.Path]::DirectorySeparatorChar)
                    }
                } catch { }
            }
        }
        $argAllowed = $false
        foreach ($pfx in $allowedPrefixes) {
            if ($imarisArgumentPath.StartsWith($pfx, [StringComparison]::OrdinalIgnoreCase)) { $argAllowed = $true; break }
        }
        if (-not $argAllowed) { throw '[E_ARG_OUTSIDE] 参数文件必须位于工具目录或已配置的用户数据目录内。' }
        $imarisArgumentData = Get-Content -LiteralPath $imarisArgumentPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $CommandArguments = @($imarisArgumentData.arguments)
    }
    foreach ($imarisFolder in @($imarisLocal.temp, $imarisLocal.pip_cache, $imarisLocal.results)) {
        $imarisAbsolute = [IO.Path]::GetFullPath($imarisFolder)
        if (-not $imarisAbsolute.StartsWith($imarisWorkspace + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
            throw "[E_WORKSPACE_OOB] 项目输出路径超出工作目录范围：$imarisAbsolute"
        }
        New-Item -ItemType Directory -Path $imarisAbsolute -Force | Out-Null
    }
    $env:TEMP = $imarisLocal.temp
    $env:TMP = $imarisLocal.temp
    if ($imarisLocal.native_alias -and (Test-Path -LiteralPath $imarisLocal.native_alias)) {
        $relTemp = ([IO.Path]::GetFullPath($imarisLocal.temp).Substring($imarisWorkspace.Length).TrimStart('\'))
        $env:TEMP = if ($relTemp) { Join-Path $imarisLocal.native_alias $relTemp } else { $imarisLocal.native_alias }
        $env:TMP = $env:TEMP
    }
    $env:PIP_CACHE_DIR = $imarisLocal.pip_cache
    $env:PYTHONDONTWRITEBYTECODE = '1'
    if ($imarisLocal.imaris_install) {
        $env:PATH = $imarisLocal.imaris_install + ';' + $env:PATH
    }
    Set-Location -LiteralPath $imarisWorkspace
    & $Executable @CommandArguments
    $imarisCommandExitCode = $LASTEXITCODE
}
finally {
    Set-Location -LiteralPath $imarisOriginalLocation.Path
    foreach ($imarisVariable in $imarisOldEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($imarisVariable, $imarisOldEnvironment[$imarisVariable], 'Process')
    }
}
exit $imarisCommandExitCode
