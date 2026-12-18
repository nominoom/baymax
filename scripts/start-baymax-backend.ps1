# Start-Baymax-Backend.ps1
# Boot-safe background launcher with dependency wait, duplicate check, and bounded crash recovery.
param(
    [switch]$NoWatchdog,
    [int]$MaxRestarts = 3,
    [int]$CooldownSeconds = 15
)

$ErrorActionPreference = "Stop"
$BaymaxDir = "C:\Baymax"
$PythonExe = "C:\Baymax\.venv\Scripts\python.exe"
$LogDir = "C:\Baymax\logs"
$DataDir = "C:\Baymax\data"
New-Item -ItemType Directory -Force -Path $LogDir, $DataDir | Out-Null
$BackendLog = Join-Path $LogDir "baymax-backend.log"
$IntentionalStopFlag = Join-Path $DataDir "baymax_backend_intentional_stop.json"

function Write-SvcLog([string]$Msg, [string]$Level = "INFO") {
    $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') | $Level | $Msg"
    Add-Content -Path $BackendLog -Value $line -ErrorAction SilentlyContinue
    Write-Host $line
}

# Wait briefly for venv/storage readiness
for ($i = 1; $i -le 5; $i++) {
    if ((Test-Path $PythonExe) -and (Test-Path "C:\Baymax\backend\run_server.py")) {
        break
    }
    Write-SvcLog "Waiting for Baymax Python environment ($i/5)..." "WARN"
    Start-Sleep -Seconds 2
}
if (-not (Test-Path $PythonExe)) {
    Write-SvcLog "Missing Python executable: $PythonExe" "ERROR"
    exit 1
}

# Duplicate check against health endpoint
try {
    $resp = Invoke-RestMethod -Uri "http://127.0.0.1:8420/api/health" -TimeoutSec 2 -ErrorAction Stop
    if ($resp.status -eq "ok") {
        Write-SvcLog "Baymax backend already healthy on port 8420; preventing duplicate launch." "INFO"
        exit 0
    }
} catch { }

Remove-Item -Path $IntentionalStopFlag -Force -ErrorAction SilentlyContinue

$restartCount = 0
while ($true) {
    Write-SvcLog "Launching Baymax backend (attempt $($restartCount + 1))..."
    Set-Location $BaymaxDir
    & $PythonExe "C:\Baymax\backend\run_server.py"
    $exitCode = $LASTEXITCODE
    Write-SvcLog "Baymax backend exited with code $exitCode." "WARN"

    if ($NoWatchdog -or (Test-Path $IntentionalStopFlag) -or ($exitCode -eq 0)) {
        Write-SvcLog "Stopping Baymax backend supervisor cleanly." "INFO"
        break
    }

    $restartCount++
    if ($restartCount -gt $MaxRestarts) {
        Write-SvcLog "Baymax backend crash recovery exhausted ($MaxRestarts restarts). Manual intervention required." "ERROR"
        break
    }
    Write-SvcLog "Restarting Baymax backend ($restartCount/$MaxRestarts) in ${CooldownSeconds}s..." "WARN"
    Start-Sleep -Seconds $CooldownSeconds
}
