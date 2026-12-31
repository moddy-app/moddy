# Hot patch

Runs a **signed** piece of code in the live bot, without a restart. For emergencies
(a transfer stuck at night), not a way to deploy.

## Security

- `POST /hotpatch` on the internal API (`internal_api/routes/hotpatch.py`). The raw body is
  signed with an **Ed25519 private key** (`X-Signature`, base64). The bot only has the public
  key (`HOTPATCH_PUBLIC_KEY`): reading the server or its variables gives no way to sign.
- Body: `{"target": "moddy", "ts": <seconds>, "nonce": "<16+ characters>", "name", "code"}`.
  Refused when older than 60 s, signed before the process started, already used, or meant for
  another bot. Every refusal is a plain 404.
- **Turn it off**: delete `HOTPATCH_PUBLIC_KEY` on Railway. Lost or leaked private key:
  generate a pair and replace the variable.
- Each run writes its name, SHA-256 and result in the logs and the *security* webhook. The code
  itself is not logged: never put a secret in it.

## Use

`code` is the body of an async function with `bot`, `print` and `apply_source`. What it returns
comes back as text (`{"ok", "result", "output", "error"}`), 50 s at most. It runs on the bot's
event loop: a blocking loop freezes the bot.

`apply_source(module, source)` brings a loaded module to a new source **in place**: existing
instances and imported functions get the new bodies. It returns `left`, what only a restart can
bring (dictionaries, lists, methods closing over something, decorators that register).

## Rule

A hot patch disappears at the next restart: **commit the same fix** right away, and list the
patches that are live in the session log.
