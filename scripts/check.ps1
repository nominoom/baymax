<#
.SYNOPSIS
    Baymax local quality & regression check script: lint (ruff if installed), pytest suite, and offline eval harness.
#>
$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$Py = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$Pytest = Join-Path $RepoRoot ".venv\Scripts\pytest.exe"
$Ruff = Join-Path $RepoRoot ".venv\Scripts\ruff.exe"

Write-Host "=== 1. Syntax compile check ===" -ForegroundColor Cyan
& $Py -m compileall -q (Join-Path $RepoRoot "backend") (Join-Path $RepoRoot "tests")
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

if (Test-Path $Ruff) {
    Write-Host "=== 2. Ruff lint check ===" -ForegroundColor Cyan
    & $Ruff check (Join-Path $RepoRoot "backend") (Join-Path $RepoRoot "tests")
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} else {
    Write-Host "=== 2. Ruff not installed in .venv (skipping lint) ===" -ForegroundColor Yellow
}

Write-Host "=== 3. Pytest regression suite ===" -ForegroundColor Cyan
& $Pytest `
    (Join-Path $RepoRoot "tests\test_backend.py") `
    (Join-Path $RepoRoot "tests\test_phase3_memory_automations_notifications.py") `
    (Join-Path $RepoRoot "tests\test_phase4_tools_and_integrations.py") `
    (Join-Path $RepoRoot "tests\test_phase5_modular_mc_and_logs.py") `
    (Join-Path $RepoRoot "tests\test_phase6_openai_computer_agent.py") `
    (Join-Path $RepoRoot "tests\test_security_hardening.py") `
    (Join-Path $RepoRoot "tests\test_context_and_efficiency.py") `
    (Join-Path $RepoRoot "tests\test_durable_context.py") `
    (Join-Path $RepoRoot "tests\test_memory_upgrade.py") `
    (Join-Path $RepoRoot "tests\test_tool_layer_upgrade.py") `
    (Join-Path $RepoRoot "tests\test_voice_fast_handsfree.py") `
    (Join-Path $RepoRoot "tests\test_proactive_baymax.py") `
    (Join-Path $RepoRoot "tests\test_integrations_expansion.py") `
    (Join-Path $RepoRoot "tests\test_evals_and_feedback.py") `
    -k "not playwright and not real_desktop_capture and not bounded_orchestrator" -q
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "=== 4. Offline Eval Harness (64 cases) ===" -ForegroundColor Cyan
& $Py -m tests.evals --offline
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "ALL CHECKS PASSED." -ForegroundColor Green
