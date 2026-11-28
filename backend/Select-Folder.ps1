param([string]$OutputFile,[string]$InitialPath,[string]$Description='Select the folder containing original OIB / ND2 / IMS images')
$ErrorActionPreference='Stop'
$pickerRoot=$PSScriptRoot
$pickerTarget=[IO.Path]::GetFullPath($OutputFile)
if (-not $pickerTarget.StartsWith($pickerRoot+'\',[StringComparison]::OrdinalIgnoreCase)) { throw 'Output must stay in tool directory.' }
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
Add-Type -AssemblyName System.Windows.Forms
$picker=New-Object System.Windows.Forms.FolderBrowserDialog
$picker.Description=$Description
$picker.ShowNewFolderButton=$false
if (Test-Path -LiteralPath $InitialPath -PathType Container) { $picker.SelectedPath=$InitialPath }
$pickerResult=$picker.ShowDialog()
$pickerData=@{cancelled=($pickerResult -ne [System.Windows.Forms.DialogResult]::OK);path=$picker.SelectedPath}
[IO.File]::WriteAllText($pickerTarget,($pickerData|ConvertTo-Json),[Text.UTF8Encoding]::new($false))
$picker.Dispose()
