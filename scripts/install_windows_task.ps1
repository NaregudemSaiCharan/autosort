$ErrorActionPreference = "Stop"

$ProjectDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$SrcDir = Join-Path $ProjectDir "src"
$TaskName = "DownloadSorterDaemon"

$PythonCmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
if (-not $PythonCmd) {
    $PythonCmd = Get-Command python.exe -ErrorAction Stop
}

$EnvWrapper = "set PYTHONPATH=$SrcDir&& `"$($PythonCmd.Source)`" -m download_sorter start --interval 3600 --no-console"
$Action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$EnvWrapper`"" -WorkingDirectory $ProjectDir
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Force | Out-Null

Write-Host "Registered Windows Scheduled Task '$TaskName'."
Write-Host "Start it now with:"
Write-Host "  Start-ScheduledTask -TaskName '$TaskName'"
Write-Host "Remove it later with:"
Write-Host "  Unregister-ScheduledTask -TaskName '$TaskName' -Confirm:`$false"
