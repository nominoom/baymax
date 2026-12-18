# Start-Baymax-Voice.ps1
# Runs Baymax Voice Activation Daemon inside the interactive user desktop session ONLY (AtLogOn).
$ErrorActionPreference = "Continue"

$BaymaxRoot = "C:\Baymax"
$PythonExe = Join-Path $BaymaxRoot ".venv\Scripts\python.exe"
$LogDir = Join-Path $BaymaxRoot "logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$LogFile = Join-Path $LogDir "baymax-voice.log"

Set-Location $BaymaxRoot

# Ensure single user-session voice daemon
$existing = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
    $_.CommandLine -like "*backend.services.voice.daemon*"
}
if ($existing) {
    exit 0
}

# Wait briefly for backend HTTP server on 127.0.0.1:8420
$deadline = (Get-Date).AddSeconds(35)
while ((Get-Date) -lt $deadline) {
    try {
        $resp = Invoke-WebRequest -Uri "http://127.0.0.1:8420/api/health" -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop
        if ($resp.StatusCode -eq 200) { break }
    } catch { }
    Start-Sleep -Seconds 1
}

Add-Content -Path $LogFile -Value "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] Starting Baymax User-Session Voice Daemon..."
& $PythonExe -m backend.services.voice.daemon *>> $LogFile
