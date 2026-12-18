# Start-Dev.ps1 — Starts Backend (8420) and Vite Hot-Reload Dev Server (5173)
$NodeDir = "C:\Users\stnoo\AppData\Local\Microsoft\WinGet\Packages\OpenJS.NodeJS.LTS_Microsoft.Winget.Source_8wekyb3d8bbwe\node-v24.20.0-win-x64"
$OllamaDir = "C:\Users\stnoo\AppData\Local\Programs\Ollama"
$env:PATH = "$NodeDir;$OllamaDir;$env:PATH"

Write-Host "Starting Baymax Backend on http://127.0.0.1:8420 ..." -ForegroundColor Cyan
Start-Process -FilePath "C:\Baymax\.venv\Scripts\python.exe" -ArgumentList "C:\Baymax\backend\run_server.py" -WorkingDirectory "C:\Baymax"

Write-Host "Starting Vite Frontend Dev Server on http://127.0.0.1:5173 ..." -ForegroundColor Cyan
Set-Location "C:\Baymax\apps\web"
& "$NodeDir\npm.cmd" run dev
