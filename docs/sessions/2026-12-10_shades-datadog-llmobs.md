# Session: Shades — Datadog LLM Observability, for real

**Date:** 2026-12-10
**Agent:** Claude Code, Opus 5.5
**Asked:** "implémente datadog" (follow-up of P1-09 and of the datadog.moddy.app gate)
**Branch:** `shades` (committed locally, **not pushed**)

## Summary

- `ddtrace==4.17.2` is added to `requirements.txt`. It is imported only with
  `SHADES_TELEMETRY=datadog`.
- The exporter was checked against the **real** SDK, which found and fixed
  one bug: spans were finished at replay time, so every duration included
  the export delay.
- A Datadog dashboard was created in the EU org.
- `datadog.moddy.app` now redirects (after the Discord login) to the
  dashboard's shared link.

## Changes Made

- `requirements.txt`: `ddtrace==4.17.2`.
- `shades/telemetry_datadog.py`:
  - each span is opened at its real start and finished at its real end
    (`finish(finish_time=...)`), with no context manager;
  - `LLMObs.enable(..., integrations_enabled=False, service=, env=)`;
  - `agent_service=` replaces the deprecated `ml_app=` (ddtrace 4);
  - `total_tokens` is added on `llm` spans;
  - `DD_SERVICE` (default `moddy`) and `DD_ENV` (default `production`).
- `tests/shades/test_telemetry.py`:
  - the fake SDK now has the real shape (spans are returned started and
    finished by `finish()`);
  - durations are checked;
  - a new contract test checks our calls against the installed ddtrace
    signatures;
  - the fallback test no longer turns on the real SDK.
- Docs: `docs/infra/RAILWAY.md`, `docs/features/SHADES.md`,
  `docs/features/shades/PLAN.md` (§15.1, §19 q21).

## Outside the repository

- **Datadog (EU org):** the dashboard "Moddy — Shades (LLM Observability)",
  id `eeh-fcz-ugp`, 14 widgets:
  - turns, LLM calls, tokens and cost;
  - turns by outcome, and turn latency p50 / p95;
  - calls by model, tokens by role, cost by tier;
  - LLM error rate;
  - actions by status;
  - p95 latency of each step;
  - judge verdicts.

  It also has an **open** shared link (anyone holding it can see it, as
  accepted on 2026-12-08).
- **Cloudflare (Jules' account):** the Worker `moddy-datadog-gate` has a new
  secret, `DATADOG_DASHBOARD_URL`, set to that link. Checked: without a login,
  `datadog.moddy.app` sends a 302 to the Access login, and the link appears
  nowhere in the page.

## Verified / not verified

- **Verified** with the real ddtrace 4.17.2: spans captured just before
  sending have the right parent/child links, the real start and the real
  duration (900 ms and 700 ms in the probe), plus the token metrics and our
  tags. With `DD_APM_TRACING_ENABLED=false`, no APM traffic is sent.
- **Measured:** `import ddtrace.llmobs` + `LLMObs.enable` ≈ **24 MB of RSS**
  (macOS, Python 3.11). Not measured on the Railway image.
- **Not verified:**
  - Datadog has never received a Moddy span. The org has no LLM
    Observability data at all ("No valid indexes"), so the widget queries
    use the documented attribute names (`@ml_app`, `@meta.span.kind`,
    `@name`, `@metrics.*`, tags `outcome`, `role`, `tier`, `status`,
    `decision`) but have not been seen working;
  - facets for the custom tags and for `@metrics.cost_micros` may need to be
    created in Datadog once the first spans arrive;
  - the price of LLM Observability.
- **Tests:** `test_telemetry.py`, `test_light_imports.py` and
  `test_ram_budget.py` give 28 passed. The full suite was **not** rerun in
  this session: the P2-01 session is editing the same checkout, and its code
  is still in progress.

## To do by the team

1. Deploy the `shades` branch (nothing is pushed yet).
2. On Railway, set:
   - `SHADES_TELEMETRY=datadog`;
   - `DD_API_KEY` (a Datadog API key of the US5 org);
   - `DD_SITE=datadoghq.eu`;
   - `DD_APM_TRACING_ENABLED=false`;
   - optionally, `SHADES_TELEMETRY_CONTENT_GUILD_IDS` for the test servers.
3. After the first turns:
   - open the dashboard and check each widget;
   - create the missing facets (`outcome`, `role`, `tier`, `status`,
     `decision`, `@metrics.cost_micros`);
   - check the RSS on Railway.
4. Access policy of `datadog.moddy.app`: still e-mail based. Switch it to the
   team's Discord ids once they are given.
5. Write the Datadog-side erasure procedure (§19 q21).

## API exposée

- `shades.telemetry_datadog.DatadogExporter.from_env(env, *, llmobs=None)` now
  reads `DD_SERVICE` and `DD_ENV` as well, and calls
  `LLMObs.enable(agent_service=, agentless_enabled=, api_key=, site=,
  integrations_enabled=False, service=, env=)`.
- `DEFAULT_ML_APP = "moddy-shades"`, `DEFAULT_SERVICE = "moddy"`,
  `DEFAULT_ENV = "production"`.
- Each replayed span: `dd.start_ns` = the real start, then
  `dd.finish(finish_time=real_end_seconds)`.
- `llm` spans also carry the `total_tokens` metric.
- Trap: Datadog dashboard queries rely on the ml_app being `moddy-shades`. If
  `DD_LLMOBS_ML_APP` changes, the dashboard shows nothing.

## Correction: the Datadog org is US5, not EU

The team's Datadog org is on **US5** (`us5.datadoghq.com`). The first setup
assumed EU, so:

- `scripts/set_datadog_key.sh` checked keys against `api.datadoghq.eu` and
  refused every real key (HTTP 403). It now checks against
  `api.us5.datadoghq.com`.
- `DD_SITE` must be `us5.datadoghq.com` (docs and tests updated). The code
  never hard-coded a site: it reads `DD_SITE`.
- The dashboard `eeh-fcz-ugp` was created in an **EU** org (the one the
  Datadog MCP of that session was connected to). Its definition is exported in
  `docs/infra/datadog/shades-dashboard.json`, to import into the US5 org.
  Then the `DATADOG_DASHBOARD_URL` secret of the Worker `moddy-datadog-gate`
  must point to the new shared link (`p.us5.datadoghq.com/...`), and the EU
  copy can be deleted.

Done the same day: the dashboard was recreated in the US5 org as
**`3p2-tm9-iu8`** (open shared link), the Worker secret
`DATADOG_DASHBOARD_URL` now points to it (checked: `datadog.moddy.app` without
login still gives a 302 to the Access login), and the EU copy `eeh-fcz-ugp`
was deleted. Railway `MODDY` (production) now has `DD_API_KEY`,
`DD_SITE=us5.datadoghq.com`, `SHADES_TELEMETRY=datadog` and
`DD_APM_TRACING_ENABLED=false`, set without a redeploy. Spans start once the
`shades` branch is deployed.
