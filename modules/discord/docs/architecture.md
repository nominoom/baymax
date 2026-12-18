# Baymax Discord Module — Architecture & VPS Migration Guide

## Architecture
- **Process Isolation**: `modules/discord` (`baymax_discord`) runs in its own Python `.venv`, process, database (`data/discord/discord.db` in SQLite WAL mode), and crash domain. It never imports from Baymax's `backend/` and Baymax never imports from `baymax_discord`.
- **Ports & Adapters (`ports.py`)**: Core cogs depend only on `SecretStore`, `AIProvider`, `HostBridge`, and `Clock`. Startup auto-selects Standalone vs Baymax adapters based on `BAYMAX_HOST_URL` + `BAYMAX_MODULE_TOKEN`.
- **Module API v1**: Served on `127.0.0.1:<port>` with per-module bearer token auth (`module_discord_token` in Windows Credential Manager).
- **Trust Separation**: All Discord content is untrusted. No Discord user text reaches Baymax's personal agent or personal tools. Owner-initiated tools flow Baymax -> module with `external_write` enforced at `approval_required`, and Baymax Emergency STOP calls `/module/v1/lifecycle/pause`.

## Moving the Bot to a VPS (Config-Only)
1. Provision a Linux VPS (or Docker host) with Postgres (optional) or persistent disk for SQLite.
2. Copy `modules/discord/` or build the included `Dockerfile`.
3. Configure `.env`:
   - Set `DISCORD_BOT_TOKEN`, `DISCORD_CLIENT_ID`, `DISCORD_CLIENT_SECRET`, `DISCORD_REDIRECT_URI`
   - Leave `BAYMAX_HOST_URL` blank (automatically selects Standalone adapters)
   - Set `DATABASE_URL=postgresql+asyncpg://user:pass@host:5432/baymax_discord` (or keep SQLite)
   - Optionally set `STANDALONE_OPENAI_API_KEY` for opt-in guild AI
4. Run Alembic migrations (`alembic upgrade head`) and start `python -m baymax_discord`.
