# Uninstall-Startup-Tasks.ps1
param(
    [ValidateSet("All", "BaymaxBackend", "MinecraftServer", "BaymaxUI")]
    [string]$Targets = "All"
)

$ErrorActionPreference = "Stop"
$selectedTasks = switch ($Targets) {
    "BaymaxBackend" { @("BaymaxBackendService") }
    "MinecraftServer" { @("BaymaxMinecraftServer") }
    "BaymaxUI" { @("BaymaxDesktopUI") }
    default { @("BaymaxMinecraftServer", "BaymaxBackendService", "BaymaxDesktopUI", "BaymaxPersonalAIAssistant") }
}

foreach ($tname in $selectedTasks) {
    if (Get-ScheduledTask -TaskName $tname -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $tname -Confirm:$false
        Write-Host "Removed scheduled task: $tname" -ForegroundColor Yellow
    } else {
        Write-Host "Scheduled task not registered: $tname" -ForegroundColor Gray
    }
}
