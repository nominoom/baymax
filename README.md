# Project Baymax — Autonomous Personal AI Assistant

Baymax is a persistent, locally hosted personal AI assistant and autonomous task engine designed for Windows 11 (`HP EliteBook 840 G8`, Intel Core i5-1145G7, 32 GB RAM).

## Architecture Overview

- **Backend (`C:\Baymax\backend`)**: Python 3.13, FastAPI, Pydantic v2, SQLAlchemy 2.0 (SQLite WAL + FTS5), APScheduler (`America/Detroit` with idempotency keys, timeouts, retries, and stale-run recovery), `psutil` hardware telemetry, `faster-whisper` (`int8` CPU local STT), `kokoro-onnx` 82M + `piper-tts` local neural TTS (streaming `24 kHz` mono `PCM16` via `/ws/tts` with technical/Minecraft pronunciation normalization and voice barge-in interruption), `pypdf` PDF text extraction, `playwright` Chromium automation, `mss`/`pyautogui`/`send2trash`/`pywin32` desktop & file control, and `keyring` (Windows Credential Manager secret storage).
- **Exclusive Cloud Reasoning Engine (`ChatGPT / OpenAI`)**: Powered by OpenAI's **ChatGPT models (`gpt-5.4-mini` default, `gpt-5.4`, `gpt-5.4-nano`, `gpt-5.5`, `gpt-4.1-mini`, `gpt-4.1`, `gpt-4o-mini`, `gpt-4o`)** via a pooled module-level `AsyncOpenAI` client in `backend/ai/openai_client.py` and `backend/agents/openai_agent.py`, with multi-step function calling, prompt-cache-friendly static prefixes (`prompt_cache_key="baymax-agent-v1"`, static `system_prompt` + editable `core_profile`, deterministic `tools` ordering, and per-turn situational context in `backend/agents/context.py` with `system.get_time` date math), and desktop/browser visual feedback. Local deterministic monitoring (CPU/RAM/GPU/Minecraft/UI/STT/TTS) runs locally without cloud API tokens, and local Ollama fallback remains available when explicitly selected.
- **$10/month API Budget & Cost Protection**: Computes monthly/daily spend and prompt-cache hit rate (`cache_hit_rate_percent`) via SQL aggregates over `api_usage_logs` (including partial/estimated usage for cancelled and errored streams), fires an `$8.00` warning alert, and enforces a hard `$10.00/month` cutoff on cloud AI turns while keeping all local dashboards operational. (Local cost tracking is an estimate based on API token counts; OpenAI Platform billing is authoritative.)
- **Durable Conversational Context (`backend/agents/conversation_memory.py`)**:
  - **Tool Activity Memos**: Each assistant turn persists executed tool calls, compact summaries, and extracted entity IDs (`event_id`, `message_id`, `thread_id`, `file_id`, `course_id`, etc.) in `messages.tool_activity_json` so follow-ups like *"move the second one"* or *"reply to that email"* resolve reliably.
  - **Rolling Conversation Summaries & Voice Rotation**: Conversations exceeding 12 turns or ~6,000 tokens are incrementally summarized into `conversations.summary` (using `gpt-5.4-nano` with an offline extractive fallback) while keeping the latest ~10 turns in full. Idle voice conversations automatically rotate after `voice_conversation_rotate_hours` (default `4` hours) and carry a summary forward.
  - **Attachment Compaction & On-Demand Lookup**: Inline file contents are kept on the turn they were uploaded and replaced in later turns with a one-line reference (filename, size, 3-sentence summary); the read-only `conversations.read_attachment` tool retrieves exact passages on demand.
  - **Structured Per-Tool Compactors**: Calendar, Gmail, Canvas, Minecraft logs, and generic tool outputs are compacted into guaranteed-valid JSON with `"truncated": true` and `"truncation_hint"` rather than raw string slicing.
  - **FTS5 Conversation Summary Search**: Summaries are indexed in SQLite `conversations_fts` and searchable via the read-only `conversations.search` tool.
- **Upgraded Long-Term Memory (`backend/memory/manager.py`, `apps/web/src/components/memory/MemoryView.tsx`)**:
  - **Hybrid FTS5 + Vector RRF Retrieval**: Combines SQLite FTS5 `bm25` ranks with NumPy cosine similarity over stored float32 embeddings (`text-embedding-3-small` with `ApiUsageLog` cost tracking or local offline embeddings via `memory_embedding_provider`), fused via Reciprocal Rank Fusion (`k=60`) and re-ranked by importance and recency decay. Retrieval queries use the last 2–3 conversation turns.
  - **Background LLM Extraction & Memory Inbox**: After each completed non-trivial turn, a background `gpt-5.4-nano` job extracts structured candidates `{content, category, importance, expires_at, sensitivity, supersedes_id, tags}` with date-expiry inference. The **Memory Inbox** supports batch approve/reject and an optional `memory_auto_approve_non_sensitive` toggle — anything matching `SENSITIVE_PATTERN` is **never** auto-approved.
  - **Core Profile Sync & Memory Tools**: Approved memories tagged `"core"` sync into the static `core_profile` setting. Exposed tools: `memory.search` (`read_only`), `memory.remember` (`managed`, creates a pending candidate), `memory.update` (`approval_required`), and `memory.forget` (`approval_required`), plus voice confirmation (*"yes, remember that"*).
  - **Daily Purge & Nightly Consolidation**: Expired retention/date-bound records are purged daily at 3:30 AM, and nightly consolidation at 3:45 AM merges near-duplicates via `superseded_by` and sends a weekly *"What I Learned This Week"* digest notification.
- **Settings**: `core_profile` (editable in **Settings -> AI Engine**) injects static user/school/preference context into the cached system prompt; `voice_conversation_rotate_hours` (default `4`) controls idle voice conversation rotation; `memory_auto_approve_non_sensitive` (default `false`) and `memory_embedding_provider` (`openai` | `local` | `off`, default `openai`) configure memory extraction and hybrid embeddings; an in-memory settings cache (`backend/core/settings_cache.py`) and short-TTL tool/integration schema cache speed up per-turn requests and invalidate automatically on updates.
- **Windows Computer Control, Browser Automation & 3-Tier Safety**:
  - **Automatic**: Read-only telemetry, system metrics, approved file search/read, window listing, browser DOM read, and Minecraft log/TPS diagnostics.
  - **Managed**: Allowlisted app launches, window focus/move/resize, approved workspace file writes/renames, desktop GUI clicks/typing (`windows.desktop_action`), and persistent-profile Playwright browser interactions (with strict anti-CAPTCHA / anti-bot blocking).
  - **Protected**: File deletion (`send2trash` to Windows Recycle Bin), process termination, Minecraft Start/Stop/Restart, risky/destructive shell commands, and external writes always require explicit user confirmation (`Confirm` / `Reject`).
  - **Prompt-Injection Taint Guard**: Every tool result from `gmail.*`, `drive.*`, `canvas.*`, `browser.*`, `files.read`, `files.search_contents`, and `minecraft.read_logs` is wrapped in `<untrusted_external_data source="...">` tags and marks the active agent task `tainted`. While tainted, `gmail.send_*`, `gmail.create_draft`, `browser.fill_field`, `browser.click`, `windows.run_command`, `files.write_or_edit`, and outbound network actions (`browser.open_url`, `minecraft.run_command`, and `external_write` tools) are automatically escalated to the **Protected** tier with the escalation reason displayed on the approval card.
  - **Emergency STOP**: Floating top-bar `STOP` control immediately cancels all active ChatGPT agent tasks, streams, and pending approvals until resumed.
- **Local API Hardening & Per-Install Token Auth**:
  - Generates a random 32-byte per-install API token on first run and stores it in Windows Credential Manager (`BaymaxPersonalAssistant` / `baymax_local_api_token`).
  - Every `/api/*` endpoint and WebSocket (`/ws/telemetry`, `/ws/tts`, `/ws/voice`, `/ws/voice/worker`) requires the token via `Authorization: Bearer <token>`, `X-Baymax-Token: <token>`, or the `HttpOnly, SameSite=Strict` `baymax_api_token` cookie set on first same-origin `GET /` load (only `/api/health` and `/api/integrations/google/callback` are exempt).
  - Enforces an explicit CORS origin allowlist (`127.0.0.1:8420`, `localhost:8420`, Vite `5173`, and Tauri origins), rejects WebSocket upgrades with non-allowlisted `Origin` headers, and applies `TrustedHostMiddleware` (`127.0.0.1` / `localhost` only) to block DNS rebinding.
  - PowerShell scripts can retrieve the token from Windows Credential Manager using `scripts/Get-BaymaxApiToken.ps1`.
  - **Settings**: `session_timeout_minutes` (default `480` minutes, configurable in **Settings -> Memory Policy, Voice Subsystem & Remote Access**) controls the `baymax_api_token` cookie lifetime (`Max-Age`). The legacy `remote_auth_required` toggle has been removed because local API token authentication is always enforced.
- **Universal AI Tool Framework & Connected Integrations (`Phase 04` + Tool Layer Upgrade)**:
  - Pydantic-validated tools with structured WHEN/when-NOT descriptions, parameter docs, and structured error payloads (`{ok: false, error_code, message, hint, retryable}`): Canvas LMS (`list_courses`, `list_assignments`, `list_announcements`, `academic_overview`, `get_course_syllabus`, `list_course_pages`, `read_page`, `list_files`, `get_grades_detail`), Google Calendar, Gmail, Google Drive (including Protected `drive.create_document` & `drive.append_to_document`), Local Notes, Memory (`memory.search`/`remember`/`update`/`forget`), Conversations (`conversations.search`/`read_attachment`), Weather (`weather.current_and_forecast` via Open-Meteo), Timers (`timers.set`/`list`/`cancel` spoken reminders via APScheduler), Clipboard (`clipboard.read`/`write`), Audio/Media (`audio.set_volume`, `media.play_pause`), Safe Calculator (`utils.calculate`), `automation.propose`, and `tools.undo_last` (Protected undo of the most recent reversible write).
  - **Parallel Execution & Retries**: Independent Automatic-tier tool calls execute concurrently via `asyncio.gather` (bounded semaphore) while preserving exact result order and keeping Managed/Protected calls sequential; `retry_eligible` read-only tools automatically retry transient errors (timeouts, 429, 5xx) up to 2 times with exponential backoff + jitter (writes are never retried).
  - 3-tier centralized permission manager (`read_only` auto-authorized, `approval_required` with SHA-256 parameter hashing, undo payload recording & expiration, `restricted` blocked) + global External Tools kill switch.
  - Model-driven `automation.propose` on the OpenAI path (keeping regex NL automation parsing and `backend/agents/orchestrator.py` as offline Ollama fallbacks).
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
- **Fast & Hands-Free Voice Loop (`backend/services/voice/fast_voice.py`, `backend/services/tts/normalizer.py`, `backend/services/stt.py`)**:
  - **Headless Streaming TTS**: Plays synthesized phrases incrementally through `PhraseStreamBuffer -> tts_service.create_session -> bounded queue -> sounddevice` instead of waiting for full-response synthesis, with instant barge-in cancellation.
  - **Latency Masking (`AckBank`)**: Pre-synthesizes short tool-specific and generic acknowledgments at startup (*"Looking at your calendar."*, *"Let me check."*, *"One sec."*) and speaks one on tool `"running"` events or after `~700ms` with no token (never repeating back-to-back, skipped if speech already started, interruptible).
  - **Hands-Free Voice Approvals**: Speaks a concise one-sentence summary of pending Protected actions (*"I'll send the email 'Lab Report' to dr.lee@uni.edu — okay?"*) and routes explicit spoken *"yes"* / *"no"* / *"cancel"* replies to `/api/tools/approvals/{id}/decide` with full parameter-hash verification. Ambiguous replies fail safe to reject; destructive tools (`files.recycle`, `windows.run_command`, `minecraft.control_server`, `memory.forget`, `calendar.delete_event`, etc.) cannot be approved by voice unless the **`voice_allow_destructive_approvals`** setting (default `false`) is explicitly enabled in **Settings -> Voice Activation**.
  - **Adaptive Endpointing & Dynamic STT Prompt**: Shortens trailing silence for crisp commands and extends it mid-clause; refreshes Whisper's `initial_prompt` hourly from cached Google Calendar titles, Canvas course names, and approved project/academic memories.
  - **Speech Normalization & Rolling Latency Metrics**: Normalizes dates, 12h/24h times, units (`°F`, `mph`, `KB`, etc.), numbers/versions, and Windows/POSIX file paths for natural speech, and tracks rolling `p50 / p95` per-stage timings (`time_to_first_audio_ms`, `endpointing_ms`, `stt_ms`, `router_ms`, `ai_ttft_ms`, `tool_ms`, `tts_first_audio_ms`) in **Settings -> Voice Activation**.

### 2b. Proactive Routines, Event-Driven Triggers & Speech Policy
- **Agent-Backed Unattended Routines (`backend/automations/scheduler.py`)**: Scheduled routines (`morning_briefing`, `evening_review`, `weekly_planning`, custom prompts) run through the real OpenAI agent (`run_openai_agent_task_sync(unattended=True)`) with the full tool framework, per-routine cost caps (`routine_default_cost_cap_usd`, default `$0.15`), and a separate capped monthly sub-budget (`background_routine_monthly_budget_usd`, default `$2.00`) so background runs cannot exhaust interactive chat. Unattended runs **never** execute Protected tools; they queue a pending approval and raise an `approval_required` notification. Ollama remains the offline fallback.
- **Built-In Presets**: Toggleable **Morning Briefing**, **Evening Wrap-Up**, **Weekly Planning** (proposes study blocks as pending calendar events), and **Deadline Nudges** (24h / 3h / 30min escalating Canvas alerts, automatically suppressed once submitted).
- **Event-Driven Triggers (`backend/automations/triggers.py`, `/api/triggers`)**: Polls Gmail incrementally via `history.list` (by `historyId`) with structured classification (meeting invites, deadlines, urgent), Canvas diffs, Google Calendar changes, and Minecraft server down / sustained low-TPS events, dispatching matching `"when <source> matches <condition> then <agent instruction>"` rules.
- **Proactive Speech Policy, Reminders & Daily Digest (`backend/services/proactive_speech.py`)**: Scores notifications (`0–100`) and speaks high-importance alerts / Morning Briefing only when `proactive_speech_enabled` is on and not suppressed by Do Not Disturb (`proactive_dnd_enabled`), quiet hours, an active calendar meeting, a full-screen app/game, or an active mic (otherwise queues a soft chime + notification). Supports `"what did I miss?"` voice catch-up, relative voice reminders (`"remind me in 20 minutes to check the oven"`) with spoken `"snooze [N minutes]"` / `"done"` replies, and a daily low-priority digest (`low_priority_digest_hour`, default `19`).

### 2c. Expanded Integrations, MCP Client, Eval Harness & Feedback Loop
- **Multi-Account Google (`backend/security/google_oauth.py`, `/api/integrations/google/accounts`)**: Stores per-account tokens under namespaced keyring keys (`google_oauth_tokens:<account_id>`) with labels (`School`, `Personal`, etc.). Reads merge across all connected accounts (including merged `calendar.find_free_slots`); writes require an explicit `account` when multiple accounts are connected and display the target account on the approval card.
- **Gmail, Notion, Canvas Digest & MCP Client**:
  - Gmail adds `gmail.modify_message` (label/archive/mark-read, Managed), `gmail.extract_attachment_text` (PDF/DOCX, Automatic, untrusted-wrapped), email triage, and opt-in local writing-style learning (`gmail_style_learning_opt_in`, default `false`).
  - Notion (`backend/integrations/adapters/notion.py`, `/api/integrations/notion/*`) stores its token in Windows Credential Manager and exposes `notion.search`, `notion.read_page` (untrusted-wrapped), `notion.create_page` (Protected), and `notion.append_blocks` (Protected).
  - Canvas adds `canvas.course_digest` combining syllabus dates, upcoming assignments, and merged free calendar slots into a study plan.
  - MCP Client (`backend/integrations/mcp_client.py`, `/api/mcp/servers`) discovers stdio and HTTP MCP tools into `TOOL_REGISTRY` with a default **Protected** tier until explicitly marked Trusted, and wraps all MCP outputs as `<untrusted_external_data>`.
- **Evaluation Harness, Feedback & Trace (`tests/evals/`, `/api/feedback`, `scripts/check.ps1`)**:
  - 64-case dataset in `tests/evals/dataset.json` runnable offline (`python -m tests.evals --offline`) or live (`python -m tests.evals --model gpt-5.4-mini --judge`), saving comparison reports to `data/evals/`.
  - Feedback API & UI (`FeedbackView.tsx`) plus voice commands (`"that was wrong"`, `"good answer"`) linked to per-turn traces (`Message.trace_json`), with one-click **"Add to eval set"**, per-feature budget breakdown (`by_feature`), pinned `backend/requirements.lock`, unified `selected_model` setting, and modular `backend/api/routers/`.

### 3. Run Automated Tests & Quality Checks
```powershell
powershell -ExecutionPolicy Bypass -File C:\Baymax\scripts\check.ps1
```
