# Get-BaymaxApiToken.ps1
# Retrieves Baymax's per-install local API token from Windows Credential Manager (keyring).
param(
    [string]$BaymaxDir = "C:\Baymax"
)

$ErrorActionPreference = "Stop"
$PythonExe = Join-Path $BaymaxDir ".venv\Scripts\python.exe"
if (-not (Test-Path $PythonExe)) {
    $PythonExe = "python"
}

$token = & $PythonExe -c "import sys; sys.path.insert(0, r'$BaymaxDir'); from backend.security.credentials import get_or_create_api_token; print(get_or_create_api_token())"
if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($token)) {
    throw "Failed to retrieve Baymax local API token from Windows Credential Manager."
}
Write-Output $token.Trim()
