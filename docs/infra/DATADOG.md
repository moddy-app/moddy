# Datadog — bot health and activity

`cogs/datadog_metrics.py` sends the bot's state to Datadog every 30 s, without
an agent (`utils/datadog_metrics.py`, `POST /api/v2/series`). A lost batch is
dropped; it never affects the bot.

## Variables (Railway, bot service)

| Variable | Default | Role |
|---|---|---|
| `DD_API_KEY` | empty = **off** | API key of the US5 organisation (secret) |
| `DD_SITE` | `us5.datadoghq.com` | A key from another region is refused (HTTP 403) |
| `DD_ENV` | `production` | `env` tag; set `development` on the dev bot |
| `DD_SERVICE` | `moddy` | `service` tag |
| `MODDY_DATADOG_METRICS` | `1` | `0` turns the metrics off |

## Metrics (`moddy.bot.`)

| Metric | Type | Tags |
|---|---|---|
| `up`, `guilds`, `members`, `uptime_s`, `memory_mb`, `cpu_percent`, `database.up`, `redis.up` | gauge | |
| `latency_ms` | gauge | `shard` |
| `commands` | count | `command` (root name), `status` |
| `errors` | count | `source` (logger), `level` |
| `gateway.events`, `guilds.joined`, `guilds.left` | count | |

Metadata only: no guild id, user id or content. `database.up` / `redis.up` say
whether the bot currently holds a client, they do not probe the server.

`command` creates one series per command name and status: watch the custom
metrics count of the Datadog plan.

## Dashboard

Import `docs/infra/datadog/bot-dashboard.json` in the US5 organisation
(*Dashboards -> New -> Import dashboard JSON*), then share it with secure embed
and put its URL and credential in the `DATADOG_EMBED_URL` /
`DATADOG_EMBED_CREDENTIAL` secrets of the `moddy-datadog-gate` Worker, which
serves https://datadog.moddy.app. Importing the widgets into the dashboard the
portal already shows avoids touching the Worker.
