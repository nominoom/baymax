# Install-Startup-Tasks.ps1
# Generates, validates, and (ONLY with -Approve) registers Windows Task Scheduler autostart tasks.
param(
    [ValidateSet("All", "BaymaxBackend", "MinecraftServer", "BaymaxUI")]
    [string]$Targets = "All",
    [switch]$ValidateOnly,
    [switch]$Approve
)

$ErrorActionPreference = "Stop"
$PythonExe = "C:\Baymax\.venv\Scripts\python.exe"
$XmlDir = "C:\Baymax\data\startup_tasks"

# Generate & validate XML specs dynamically from live Baymax installation paths
$rawOutput = & $PythonExe -c "
import json, logging
logging.disable(logging.CRITICAL)
from backend.db.database import SessionLocal, init_db
from backend.services.startup_manager import validate_task_definitions
init_db()
with SessionLocal() as db:
    print('BAYMAX_JSON::' + json.dumps(validate_task_definitions(db)))
"
$jsonLine = ($rawOutput | Where-Object { $_ -like 'BAYMAX_JSON::*' } | Select-Object -Last 1)
if (-not $jsonLine) {
    Write-Error "Failed to obtain validation JSON output: $($rawOutput -join [Environment]::NewLine)"
    exit 1
}
$validation = $jsonLine.Substring('BAYMAX_JSON::'.Length) | ConvertFrom-Json

Write-Host "=== Baymax Startup Pre-Flight Validation ===" -ForegroundColor Cyan
foreach ($chk in $validation.checks) {
    $mark = if ($chk.ok) { "[OK]" } else { "[FAIL]" }
    $color = if ($chk.ok) { "Green" } else { "Red" }
    Write-Host "$mark $($chk.name): $($chk.path)" -ForegroundColor $color
}

if (-not $validation.valid) {
    Write-Error "Startup validation failed. Resolve missing paths before enabling Windows autostart."
    exit 1
}

if ($ValidateOnly -or (-not $Approve)) {
    Write-Host ""
    Write-Host "Validation PASSED. No Windows Task Scheduler changes were made (pass -Approve to apply)." -ForegroundColor Yellow
    Write-Host "Validated task XML files written to: $XmlDir" -ForegroundColor Gray
    exit 0
}

$selectedTasks = switch ($Targets) {
    "BaymaxBackend" { @("BaymaxBackendService") }
    "MinecraftServer" { @("BaymaxMinecraftServer") }
    "BaymaxUI" { @("BaymaxDesktopUI") }
    default { @("BaymaxMinecraftServer", "BaymaxBackendService", "BaymaxDesktopUI") }
}

$needsAdmin = ($selectedTasks -contains "BaymaxBackendService") -or ($selectedTasks -contains "BaymaxMinecraftServer")
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

if ($needsAdmin -and (-not $isAdmin)) {
    Write-Host "Boot startup tasks require Windows Administrator approval (UAC prompt)..." -ForegroundColor Yellow
    Start-Process powershell.exe -Verb RunAs -Wait -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Approve -Targets $Targets"
    exit $LASTEXITCODE
}

foreach ($tname in $selectedTasks) {
    $xmlFile = Join-Path $XmlDir "$tname.xml"
    $xmlRaw = Get-Content -Raw -Path $xmlFile
    Register-ScheduledTask -TaskName $tname -Xml $xmlRaw -Force | Out-Null
    Write-Host "Registered Windows Scheduled Task: $tname" -ForegroundColor Green
}
