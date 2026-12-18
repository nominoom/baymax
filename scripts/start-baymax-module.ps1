<#
.SYNOPSIS
    Generic Baymax Module Launcher driven by modules/<ModuleId>/module.json.
.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start-baymax-module.ps1 -ModuleId discord
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$ModuleId
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$ModDir = Join-Path $RepoRoot "modules\$ModuleId"
$ManifestPath = Join-Path $ModDir "module.json"

if (-not (Test-Path $ManifestPath)) {
    Write-Error "Module manifest not found: $ManifestPath"
    exit 1
}

$Manifest = Get-Content -Raw -Path $ManifestPath | ConvertFrom-Json
$PyModule = $Manifest.entrypoint.module
$VenvRel = if ($Manifest.entrypoint.venv) { $Manifest.entrypoint.venv } else { ".venv" }
$PyExe = Join-Path $ModDir "$VenvRel\Scripts\python.exe"
if (-not (Test-Path $PyExe)) {
    Write-Host "Creating module virtualenv in $ModDir\$VenvRel..." -ForegroundColor Cyan
    python -m venv (Join-Path $ModDir $VenvRel)
    & (Join-Path $ModDir "$VenvRel\Scripts\pip.exe") install -e $ModDir
}

$LogDir = Join-Path $RepoRoot "logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$LogFile = Join-Path $LogDir "baymax-module-$ModuleId.log"

Set-Location $ModDir
Add-Content -Path $LogFile -Value "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] Launching Baymax module '$ModuleId' ($PyModule)..."
& $PyExe -m $PyModule *>> $LogFile
