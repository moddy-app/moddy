# Datadog bot metrics (2026-12-24)

## Why
datadog.moddy.app showed an empty dashboard: it queries `moddy.shades.*`, only
sent by the `shades` branch. The team wants it to monitor the bot itself.

## Done
- `cogs/datadog_metrics.py`, `utils/datadog_metrics.py`: agentless `moddy.bot.*` metrics.
- `bot.py`: dispatches `moddy_app_command_error` to count failed slash commands.
- `docs/infra/DATADOG.md`, `docs/infra/datadog/bot-dashboard.json`, tests.

## Decisions
- Plain HTTP with aiohttp: no `ddtrace` (RAM), no new dependency.
- Off without `DD_API_KEY`.

## Follow-ups
- Set `DD_API_KEY` on Railway, deploy, import the dashboard in the US5 organisation.
- The Shades metrics stay on their branch and keep their own exporter.
