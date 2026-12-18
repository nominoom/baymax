# Discord Application & Minimal-Permission Invite Guide

## 1. Create the Discord Application
1. Visit the **Discord Developer Portal** -> **Applications** -> **New Application**.
2. Name it (e.g. `Baymax`).

## 2. Bot Token & Intents
1. Open **Bot** -> click **Reset Token** -> copy the token into `modules/discord/.env` as `DISCORD_BOT_TOKEN=...` (never commit `.env`).
2. Keep **Public Bot** OFF unless you plan to distribute the bot publicly.
3. **Privileged Gateway Intents**:
   - **Phase 0 (`/ping`)**: Leave all privileged intents OFF.
   - **Later Phases**:
     - Enable **Server Members Intent** (`ENABLE_MEMBERS_INTENT=true`) for Welcome, Autoroles, Anti-Raid, and Sticky Roles.
     - Enable **Message Content Intent** (`ENABLE_MESSAGE_CONTENT_INTENT=true`) **only** if you enable text-based AutoMod filters, deleted/edited message logs, or keyword auto-responders. Native Discord AutoMod and slash/context-menu commands do not require it.

## 3. OAuth2 (Standalone Dashboard)
1. Open **OAuth2 -> General**.
2. Copy **Client ID** and **Client Secret** into `.env` (`DISCORD_CLIENT_ID`, `DISCORD_CLIENT_SECRET`).
3. Add Redirect URI: `http://127.0.0.1:8431/auth/callback`.

## 4. Minimal Invite URL
Open **OAuth2 -> URL Generator**:
- **Scopes**: `bot`, `applications.commands`
- **Phase 0 Minimal Permissions**: `Send Messages` + `Embed Links` (`permissions=18432`)
- **Full Server Management Permissions** (when enabling Moderation/Roles/Tickets in Phases 2–5): `Manage Roles`, `Manage Channels`, `Kick Members`, `Ban Members`, `Moderate Members`, `Manage Messages`, `View Audit Log`, `Send Messages`, `Embed Links`, `Attach Files`, `Read Message History`, `Manage Threads`, `Create Private Threads`.

URL template:
```
https://discord.com/api/oauth2/authorize?client_id=<YOUR_CLIENT_ID>&permissions=18432&scope=bot%20applications.commands
```
