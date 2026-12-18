# Start-Baymax-UI.ps1
# Interactive logon launcher for Baymax Desktop UI without opening duplicate windows.
$ErrorActionPreference = "SilentlyContinue"
$UiProfile = "C:\Baymax\data\ui_profile"
$UiUrl = "http://127.0.0.1:8420"
New-Item -ItemType Directory -Force -Path $UiProfile | Out-Null

# Wait up to 30s for Baymax backend (e.g., if booting concurrently)
$ready = $false
for ($i = 0; $i -lt 15; $i++) {
    try {
        $h = Invoke-RestMethod -Uri "$UiUrl/api/health" -TimeoutSec 2 -ErrorAction Stop
        if ($h.status -eq "ok") {
            $ready = $true
            break
        }
    } catch {
        Start-Sleep -Seconds 2
    }
}

if (-not $ready) {
    # Fallback: launch backend in background if logon ran before startup service settled
    Start-Process -FilePath "powershell.exe" -ArgumentList "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"C:\Baymax\scripts\start-baymax-backend.ps1`"" -WindowStyle Hidden
    for ($j = 0; $j -lt 10; $j++) {
        try {
            $h = Invoke-RestMethod -Uri "$UiUrl/api/health" -TimeoutSec 2 -ErrorAction Stop
            if ($h.status -eq "ok") { $ready = $true; break }
        } catch {
            Start-Sleep -Seconds 2
        }
    }
}

# Ensure User-Session Voice Activation Daemon starts after Windows login (never in Session 0)
$voiceRunning = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
    $_.CommandLine -like "*backend.services.voice.daemon*"
}
if (-not $voiceRunning -and (Test-Path "C:\Baymax\scripts\start-baymax-voice.ps1")) {
    Start-Process -FilePath "powershell.exe" -ArgumentList "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"C:\Baymax\scripts\start-baymax-voice.ps1`"" -WindowStyle Hidden
}

# Prevent duplicate Baymax desktop app window using profile marker
$existing = Get-CimInstance Win32_Process | Where-Object {
    ($_.Name -match "^(msedge|chrome|baymax)\.exe$") -and (($_.CommandLine | Out-String) -like "*ui_profile*")
}
if ($existing) {
    exit 0
}

$edgeCandidates = @(
    "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    "C:\Program Files\Google\Chrome\Application\chrome.exe"
)
$browser = $edgeCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1

if ($browser) {
    Start-Process -FilePath $browser -ArgumentList "--app=$UiUrl", "--user-data-dir=`"$UiProfile`"", "--window-size=1360,860", "--autoplay-policy=no-user-gesture-required"
} else {
    Start-Process $UiUrl
}
