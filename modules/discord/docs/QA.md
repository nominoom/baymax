# Manual QA Checklist (Real Discord Test Server)

1. **Developer Portal Setup**: Create app, copy `DISCORD_BOT_TOKEN` to `modules/discord/.env`, invite bot with minimal permissions (`permissions=18432` for Phase 0 `/ping`, full moderation permissions for Phases 2–5).
2. **Standalone Run**: Run `.\.venv\Scripts\python.exe -m baymax_discord` inside `modules/discord` -> verify `/ping` responds in Discord with latency, mode `standalone`, and Components V2 card.
3. **Plug-In to Baymax**: Open Baymax UI -> **Modules** -> verify **Discord Server Manager** card appears -> click **Enable / Start** -> verify status transitions to `running`, **Open Dashboard** loads inside `ModuleFrame`, and `discord.list_guilds` appears in Baymax's tool registry.
4. **Emergency STOP**: Click Emergency STOP in Baymax's top bar -> verify Discord module `/module/v1/health` reports `paused: true` and refuses outbound actions until resumed.
5. **Plug-Out**: Disable the module (or move `modules/discord/` aside) -> verify Baymax starts and runs with zero errors and all `discord.*` tools vanish.
6. **Moderation & Tickets**: Test `/warn` escalation, `/timeout`, `/kick`, ticket panel open -> claim -> close -> redacted HTML transcript, reaction-role `unique` / `limited_slots` modes, and leveling `/rank` card.
