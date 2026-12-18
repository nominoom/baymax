# Register-Background-Task.ps1
# Run this script manually when you want Windows Task Scheduler to start Baymax automatically on logon.
$ErrorActionPreference = "Stop"

$TaskName = "BaymaxPersonalAIAssistant"
$PythonW = "C:\Baymax\.venv\Scripts\pythonw.exe"
if (-not (Test-Path $PythonW)) {
    $PythonW = "C:\Baymax\.venv\Scripts\python.exe"
}

$Action = New-ScheduledTaskAction -Execute $PythonW -Argument "C:\Baymax\backend\run_server.py" -WorkingDirectory "C:\Baymax"
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit (New-TimeSpan -Days 0)

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Description "Persistent local background service for Baymax Personal AI Assistant" -Force
Write-Host "Registered Windows Scheduled Task '$TaskName' for user '$env:USERNAME'." -ForegroundColor Green
Write-Host "Baymax will run silently in the background on port 8420." -ForegroundColor Cyan
