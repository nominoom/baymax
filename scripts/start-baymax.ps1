# Start-Baymax.ps1 — Launches the Baymax Backend & Web Interface
$ErrorActionPreference = "Stop"

$PythonExe = "C:\Baymax\.venv\Scripts\python.exe"
$NodeDir = "C:\Users\stnoo\AppData\Local\Microsoft\WinGet\Packages\OpenJS.NodeJS.LTS_Microsoft.Winget.Source_8wekyb3d8bbwe\node-v24.20.0-win-x64"
$OllamaDir = "C:\Users\stnoo\AppData\Local\Programs\Ollama"

$env:PATH = "$NodeDir;$OllamaDir;$env:PATH"

Write-Host "=====================================================" -ForegroundColor Cyan
Write-Host "  BAYMAX — Autonomous Personal AI Assistant" -ForegroundColor Cyan
Write-Host "=====================================================" -ForegroundColor Cyan

# Ensure Ollama is running
$ollamaProc = Get-Process -Name "ollama*" -ErrorAction SilentlyContinue
if (-not $ollamaProc) {
    Write-Host "[1/3] Starting local Ollama service..." -ForegroundColor Yellow
    Start-Process -FilePath "$OllamaDir\ollama.exe" -ArgumentList "serve" -WindowStyle Hidden
    Start-Sleep -Seconds 2
} else {
    Write-Host "[1/3] Local Ollama service is running." -ForegroundColor Green
}

# Start FastAPI Backend + Autonomous Scheduler + Web Server on port 8420
Write-Host "[2/3] Starting Baymax Backend & Web UI on http://127.0.0.1:8420 ..." -ForegroundColor Green
Set-Location "C:\Baymax"
& $PythonExe "C:\Baymax\backend\run_server.py"
