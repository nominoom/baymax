# Unregister-Background-Task.ps1
$TaskName = "BaymaxPersonalAIAssistant"
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed Windows Scheduled Task '$TaskName'." -ForegroundColor Yellow
} else {
    Write-Host "Task '$TaskName' is not registered." -ForegroundColor Gray
}
