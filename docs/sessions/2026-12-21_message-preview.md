# Message preview tool (MDY-270)

## Summary
New developer tool, `devtools/preview`: one command turns a Components V2 view,
an embed or a modal into PNGs very close to the real Discord (dark + light), without
token, database or running bot.

## Changes Made
- `devtools/preview/`: targets, payload normaliser, markdown, components, embeds,
  modals, theme colours, asset cache, screenshot, CLI.
- `tests/test_message_preview.py`.
- `docs/guides/MESSAGE_PREVIEW.md`, `CLAUDE.md` (rule 15, structure, index, quick
  references).
- `requirements-dev.txt` (Playwright, Pygments), `.gitignore` (`previews/`),
  `Makefile` (`make preview`).

## Decisions & Rationale
- **Own renderer instead of an existing library**: none draws Collapsible, the
  "…" menu, the colour picker and modals. Values were read from the client's
  stylesheet and rewritten with stable class names, so a Discord deploy cannot
  break the tool.
- **Start from discord.py's payload**, not from the view objects: the picture shows
  what is really sent, and a JSON payload works too.
- **Fonts downloaded, never committed**: gg sans is proprietary.
- **Emoji errors are visible** (red box + warning): a wrong id is a frequent bug.
- **Light theme uses `utils/icon_theme.py`**, the very code the bot uses.

## Known Issues
- Desktop look only; see "Known differences" in the guide.
- The look must be updated by hand when Discord changes its client.
- Not compared pixel by pixel with a capture of the real client yet.
- `tests/test_translate_button.py::TestDefaultEnabled` already failed before this work.
- Seen with the tool, not fixed: `/moddy` shows two separators in a row under *Links*.
