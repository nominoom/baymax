# Project Baymax — Autonomous Personal AI Assistant

Baymax is a persistent, locally hosted personal AI assistant and autonomous task engine designed for Windows 11 (`HP EliteBook 840 G8`, Intel Core i5-1145G7, 32 GB RAM).

## Architecture Overview

- **Backend (`C:\Baymax\backend`)**: Python 3.13, FastAPI, Pydantic v2, SQLAlchemy 2.0 (SQLite WAL + FTS5), APScheduler (`America/Detroit` with idempotency keys, timeouts, retries, and stale-run recovery), `psutil` hardware telemetry, `faster-whisper` (`int8` CPU local STT), `kokoro-onnx` 82M + `piper-tts` local neural TTS (streaming `24 kHz` mono `PCM16` via `/ws/tts` with technical/Minecraft pronunciation normalization and voice barge-in interruption), `pypdf` PDF text extraction, `playwright` Chromium automation, `mss`/`pyautogui`/`send2trash`/`pywin32` desktop & file control, and `keyring` (Windows Credential Manager secret storage).
- **Exclusive Cloud Reasoning Engine (`ChatGPT / OpenAI`)**: Powered by OpenAI's **ChatGPT models (`gpt-5-mini` default, `gpt-5`, `gpt-5.4`, `gpt-5-nano`, `gpt-4.1-mini`, `gpt-4.1`, `gpt-4o-mini`, `gpt-4o`, `o4-mini`)** via `backend/ai/openai_client.py` and `backend/agents/openai_agent.py`, with multi-step function calling and desktop/browser visual feedback. Local deterministic monitoring (CPU/RAM/GPU/Minecraft/UI/STT/TTS) runs locally without cloud API tokens, and local Ollama fallback remains available when explicitly selected.
- **$10/month API Budget & Cost Protection**: Tracks observed OpenAI tokens in SQLite (`api_usage_logs`) using published per-model USD rates, fires an `$8.00` warning alert, and enforces a hard `$10.00/month` cutoff on cloud AI turns while keeping all local dashboards operational. (Local cost tracking is an estimate based on API token counts; OpenAI Platform billing is authoritative.)
- **Windows Computer Control, Browser Automation & 3-Tier Safety**:
  - **Automatic**: Read-only telemetry, system metrics, approved file search/read, window listing, browser DOM read, and Minecraft log/TPS diagnostics.
  - **Managed**: Allowlisted app launches, window focus/move/resize, approved workspace file writes/renames, desktop GUI clicks/typing (`windows.desktop_action`), and persistent-profile Playwright browser interactions (with strict anti-CAPTCHA / anti-bot blocking).
  - **Protected**: File deletion (`send2trash` to Windows Recycle Bin), process termination, Minecraft Start/Stop/Restart, risky/destructive shell commands, and external writes always require explicit user confirmation (`Confirm` / `Reject`).
  - **Emergency STOP**: Floating top-bar `STOP` control immediately cancels all active ChatGPT agent tasks, streams, and pending approvals until resumed.
- **Universal AI Tool Framework & Connected Integrations (`Phase 04`)**:
  - 24 Pydantic-validated tools across Canvas LMS, Google Calendar, Gmail, Google Drive, Local Notes, and blocked Level 3 operations.
  - 3-tier centralized permission manager (`read_only` auto-authorized, `approval_required` with SHA-256 parameter hashing & expiration, `restricted` blocked) + global External Tools kill switch.
  - Bounded multi-step orchestrator (`backend/agents/orchestrator.py`) with loop guards and `<untrusted_external_data>` isolation.
  - OAuth 2.0 PKCE + loopback redirect (`http://127.0.0.1:8420/api/integrations/google/callback`) for Google Calendar, Gmail, and Google Drive, plus Canvas REST API v1 pagination & snapshot diffing.
- **Experimental OS UI & Modular Monitoring Workspace (`C:\Baymax\apps\web`, `C:\Baymax\apps\desktop`)**: React 18, TypeScript, Vite, Tailwind CSS, Lucide icons, and `react-markdown` (`remark-gfm`), featuring:
  - Architectural silver-gray default palette (`#BFC1C4` / `#AEB2B7` / `#17191C`) with optional monochrome dark theme
  - Lightweight 3D-projected SVG `GeometricCore` visualization with Baymax optical reticle driven by live operational states
  - **Modular Pad Engine** (`Overview`, `AI Monitoring`, `System Monitoring`, `Minecraft Server`, `Automations`, `Custom` presets): drag-and-drop reordering, resizing, density switching, per-metric visibility toggles, duplication, removal, Level 3 detail drawer, and persistent SQLite workspace storage (`/api/workspace`)
  - Centralized WebSocket telemetry stream (`/ws/telemetry`) with automatic REST fallback, configurable refresh interval, and Page Visibility pause optimization
  - **Minecraft Server Monitor & Management (`C:\Baymax\backend\services\minecraft_monitor.py`)**: Server List Ping (SLP) reachability & player counts, `psutil` Java PID/CPU/RAM/JVM args tracking, `latest.log` + `.log.gz` parsing (joins, leaves, deaths, overload ticks), world/backup storage, permissioned RCON commands & TPS/MSPT (when Spark + RCON enabled), and confirmation-gated Start/Stop/Restart controls
  - **Unified Multi-Source Console (`C:\Baymax\backend\services\unified_logs.py`)**: Virtualized multi-source log viewer (`baymax_backend`, `ai_runtime`, `minecraft_console`, `automation_events`, `integration_errors`, `system_monitoring`) with search, severity/time filters, pause/auto-scroll, and export
  - Contextual SQLite FTS5 long-term memory retrieval, retention policies, natural-language automations, and Connected Services / 3-tier Tool Governance

## Connecting External Services & OpenAI (ChatGPT)

1. **OpenAI API Key**: Open **Settings -> ChatGPT / OpenAI Computer Agent & $10/mo API Budget**, paste your OpenAI API key (`sk-...` / `sk-proj-...`) — stored securely in Windows Credential Manager via `keyring` — choose your preferred model (`gpt-5-mini` default), and click **Test ChatGPT Connection**. Configure your monthly budget (`$10` default, `$8` warning) and **Approved Directories** (`C:\Baymax`, `C:\MinecraftServer` by default).
2. **Canvas LMS**: Open **Integrations -> Services & Academic Overview**, enter your institution URL (e.g., `https://umich.instructure.com` or `https://canvas.instructure.com`) and a Canvas Personal Access Token (`Account -> Settings -> + New Access Token`), then click **Verify & Connect** and **Sync Courses & Deadlines**.
3. **Google Workspace (Calendar, Gmail, Drive)**:
   - Create a Desktop/Web OAuth 2.0 Client in Google Cloud Console with Authorized Redirect URI `http://127.0.0.1:8420/api/integrations/google/callback`.
   - Enter the Client ID (and optional Client Secret) in **Integrations -> Google Workspace -> Save OAuth Client**, choose incremental scopes, and click **Connect Google Account**.

## Quick Start Commands

### 1. Start Production Single-Server Mode (Backend + Web UI on port `8420`)
```powershell
powershell -ExecutionPolicy Bypass -File C:\Baymax\scripts\start-baymax.ps1
```
Then open **http://127.0.0.1:8420** in your browser.

### 2. Automatic Windows Startup & Minecraft Service Management (Requires User Approval)

Baymax separates background services from the desktop UI so **Minecraft Server** (`C:\MinecraftServer`) and **Baymax Backend** start on Windows boot (`AtStartup`, no interactive login required, battery/idle sleep restrictions disabled), while **Baymax Desktop UI** launches independently at user logon (`AtLogOn`) and closing the UI never interrupts background services or agents:

- `BaymaxMinecraftServer`: Runs `C:\Baymax\scripts\start-minecraft-service.ps1`, invoking existing `C:\MinecraftServer\run.bat nogui` inside `C:\MinecraftServer` with original NeoForge modloader and `user_jvm_args.txt` (`-Xms4G` / `-Xmx16G`) untouched, duplicate Java PID guard, and bounded crash recovery.
- `BaymaxBackendService`: Runs `C:\Baymax\scripts\start-baymax-backend.ps1`, starting `backend\run_server.py` with a single-instance named Mutex (`Local\BaymaxBackendSingleInstanceMutex`), port check, database readiness retry, and 30-second Minecraft crash watchdog.
- `BaymaxDesktopUI`: Runs `C:\Baymax\scripts\start-baymax-ui.ps1`, waiting for backend health on `127.0.0.1:8420`, reusing any existing app window, and opening Edge/Chrome app mode.

**Validate startup paths & Task Scheduler XML without changing Windows startup:**
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:\Baymax\scripts\install-startup-tasks.ps1 -ValidateOnly
```

**Enable automatic startup (prompts for UAC Administrator approval for boot tasks):**
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:\Baymax\scripts\install-startup-tasks.ps1 -Approve -Targets All
```
*(Or toggle individual services in **Settings -> Windows Startup & Service Lifecycle**.)*

**Disable / Remove startup tasks:**
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:\Baymax\scripts\uninstall-startup-tasks.ps1 -Targets All
```

**Manual Service Restart & Troubleshooting:**
- Restart via **Settings -> Windows Startup & Service Lifecycle -> Restart**, or via terminal:
  - Backend: `powershell -NoProfile -ExecutionPolicy Bypass -File C:\Baymax\scripts\start-baymax-backend.ps1`
  - Minecraft: `powershell -NoProfile -ExecutionPolicy Bypass -File C:\Baymax\scripts\start-minecraft-service.ps1`
  - UI: `powershell -NoProfile -ExecutionPolicy Bypass -File C:\Baymax\scripts\start-baymax-ui.ps1`
- Startup & crash recovery logs are written to `C:\Baymax\logs\baymax-backend.log`, `C:\Baymax\logs\minecraft-startup.log`, and `C:\Baymax\logs\baymax-ui.log`.
- Intentional stops record marker files (`C:\Baymax\data\minecraft_server_intentional_stop.json` and `C:\Baymax\data\baymax_backend_intentional_stop.json`) so planned shutdowns never trigger automatic crash restarts.

### 2a. Local Wake Word & Hands-Free Conversational Voice Activation ("Hey Baymax")

- **Offline Wake-Word Engine (`sherpa-onnx` default)**: Runs an `int8` 3.3M Zipformer open-vocabulary keyword spotter locally on CPU (`backend/services/voice/wakeword.py`) with `Silero VAD` (`backend/services/voice/vad.py`), requiring zero accounts or cloud audio streaming while idle.
- **Picovoice Porcupine & openWakeWord Evaluation / Modular Adapters**: `PorcupineWakeWordEngine` and `OpenWakeWordEngine` are included behind `BaseWakeWordEngine`. Picovoice Porcupine is not used as the zero-friction default because `"Hey Baymax"` is not a built-in keyword (requiring a Picovoice account AccessKey and custom Windows `.ppn` model file); similarly, `openWakeWord` requires a trained custom `.onnx` model for `"Hey Baymax"`. Both can be activated cleanly in **Settings -> Voice Activation** if custom model files are provided.
- **Rolling In-Memory Capture & User-Session Boundary**:
  - Single-owner microphone capture (`Local\BaymaxVoiceCaptureMutex`, `backend/services/voice/capture.py`) maintains only an ephemeral `~2.5s` rolling RAM buffer so uninterrupted sentences like *"Hey Baymax, check the Minecraft server"* never clip the command.
  - Pre-login Windows boot (`Session 0`) refuses microphone capture; `scripts/start-baymax-voice.ps1` (`backend/services/voice/daemon.py`) runs in the interactive user desktop session after login and survives frontend/browser restarts.
  - Supports **Continuous Follow-Up Mode** (default `15s` window; ends on *"Thanks, Baymax"*, *"That's all"*, *"Go to sleep"*, or *"Stop listening"*) and **Interruption / Barge-In** (*"Baymax, stop"*, *"Stop"*, *"Never mind"*) with speaker self-echo suppression.

### 3. Run Automated Tests
```powershell
C:\Baymax\.venv\Scripts\pytest.exe C:\Baymax\tests -v
```
