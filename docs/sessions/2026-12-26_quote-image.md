# Quote as image (MDY-246)

## What was done
- "Quote as image" message menu: answers with the quote as a GIF.
- It replaces the "AI text tools" menu (Jules's choice: all 5 slots were taken).
  `/fix`, `/rephrase`, `/summarize` stay; the menu's modal and its texts are gone.

## Files
`cogs/quote.py`, `core/tools/quote_text.py`, `core/tools/quote_image.py`,
`cogs/text_tools.py`,
`locales/` (5 languages + 32 command locales), `tests/test_quote_image.py`,
`docs/features/QUOTE_IMAGE.md`.

## Decisions
- Look taken from Manage (`utils/quoteGifGenerator.js`), drawn with Pillow (no ffmpeg).
- The GIF alone, no container and no button (asked by the owner after the first version).
- Unsupported scripts are refused: dropping letters would misquote someone.

## Follow-ups
- Not tried with a real click on Discord yet.
- No `/quote` / `!quote`.
- CJK / Arabic messages would need another font.
