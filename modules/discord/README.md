# Baymax Discord Module (`baymax_discord`)

Standalone and Baymax plug-in Discord server-management bot (Moderation, AutoMod, Anti-Raid, Roles, Tickets, Leveling, Welcome, Logging, Custom Commands, Notifiers, Dashboard).

## Quick Start (Standalone)
```powershell
cd C:\Baymax\modules\discord
python -m venv .venv
.\.venv\Scripts\pip.exe install -e ".[dev]"
copy .env.example .env
# Edit .env and add DISCORD_BOT_TOKEN (see docs/discord_setup.md)
.\.venv\Scripts\python.exe -m baymax_discord
```

Run in API-only standby mode (no Discord token required):
```powershell
.\.venv\Scripts\python.exe -m baymax_discord --api-only
```

## Run Tests
```powershell
.\.venv\Scripts\pytest.exe -v
```
