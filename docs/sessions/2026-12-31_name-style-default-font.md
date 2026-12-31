# Name style: an effect without a font

## What was done
- Discord refuses a name effect sent without a font (`400`, code `670009`).
  "No font" is now sent as font `11`, the regular face, when an effect is set.
- `normalize_style` accepts `11` and stores it as "no font".

## Files modified
- `modules/bot_customization.py`, `tests/test_bot_customization.py`
- `docs/features/BOT_CUSTOMIZATION.md`

## Decisions
- The stored schema does not change: the dashboard keeps sending `null`.

## Known limits
- Found with `d.jsk` on one real server (Pop effect, font 11 accepted, no font
  refused). The fixed `/config` form was not tried on the real Discord.
