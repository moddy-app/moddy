# Internal API reachable over IPv6

## Problem

In production the backend could not reach the bot: uploading a welcome-message
background answered `503 bot_unavailable`, and `/staff/bot/status` answered
`503 Impossible de joindre le bot (ConnectError)`.

## Likely cause

The bot listened on `0.0.0.0` only. Railway's private network resolves to IPv6
only in environments created before 16 October 2025, and the project dates from
June 2025. Not verified on Railway (no access): a wrong `BOT_INTERNAL_URL` or
port would give the same `ConnectError`.

## Done

- `internal_api/listen.py`: one dual-stack socket, IPv4 only as a fallback.
- `main.py`: uvicorn serves on that socket. `host="::"` alone would have dropped
  IPv4, used by the public domain.
- `tests/internal_api/test_listen.py`, `docs/infra/RAILWAY.md`, `CLAUDE.md`.

Checked locally with the real server: `/health` answers on `127.0.0.1` and
`::1`; before the change `::1` raised `ConnectError`.

## Follow-ups

- Effective only once merged into `main` and redeployed.
- If `ConnectError` persists, check `BOT_INTERNAL_URL` (backend) and the bot's
  port on Railway.
- `test_gateway_logger_keeps_entries_in_memory_when_redis_push_fails` fails when
  run after `tests/internal_api`, and passes alone (not caused by this change).

## Second pass: the actual cause, the port

After deploying the IPv6 change, `ConnectError` remained. Run on the production
bot with `d.jsk`: `PORT` is `8080`, the private name is `moddy.railway.internal`,
`/health` answers on `:8080` and raises `ClientConnectorError` on `:3000`, the
port the backend calls.

`listening_sockets()` now listens on `PORT` and on `INTERNAL_PORT` (3000). The
alternative, setting `BOT_INTERNAL_URL` to `:8080` on the backend, needs a
Railway access we do not have. A busy port now raises instead of falling back
to IPv4, which Windows would accept beside another listener.

Checked locally with `PORT=8080`: `/health` answers on 8080 and 3000, IPv4 and IPv6.
