# 2026-12-22 — Moddy's icons on the dev bot (EMOJI_MIRROR)

## What was done
- The dev bot showed `:settings:` instead of icons: they are application emojis
  of the Moddy app, unusable by another application. The fix existed only on
  the `shades` branch (`226940a9`), behind `EMOJI_MIRROR=1`.
- Ported to `main` without its `gateway/config.py` part (Shades only).
- New default: with `EMOJI_MIRROR` unset, the mirror follows `ENV_MODE`
  (on in `development`, off otherwise). `1` / `0` forces it.

## Files
`minibots/emojis.py`, `bot.py`, `tests/test_minibots.py`,
`docs/features/MINIBOTS.md`, `docs/infra/RAILWAY.md`.

## Known issues / follow-ups
- Not run against Discord from this session.
- First start copies every icon (a few minutes); until then they show as text.
- Reactions and technical webhook logs are not swapped.
- `shades` has the older version of `mirror_enabled()`: keep this one when merging.
