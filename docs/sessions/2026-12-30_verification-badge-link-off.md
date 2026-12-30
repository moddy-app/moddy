# Verification badge link turned off (temporary)

- **What**: verification badges no longer link to the docs page, in every message.
- **Why**: Discord shows a custom emoji inside a masked link as raw text
  (reported on the modmail "Close this ticket?" card).
- **Files**: `utils/emojis.py`, `CLAUDE.md` (rule 7), `tests/test_verification_badge.py`.
- **To undo**: set `LINK_VERIFICATION_BADGES = True` in `utils/emojis.py`.
- **Not changed**: the "learn more" text link of `/user` (no emoji in it), and the Discord
  badges of `/user`, which link to Discord's own help page with emojis inside.
