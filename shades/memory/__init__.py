"""Shades structured memory (PLAN §9, P2-06).

- ``schema.py``   — the typed note and the write validation (pure);
- ``scopes.py``   — where a note may be used (member scope, server cap,
  origin channel recomputed at use) (pure);
- ``retrieve.py`` — which notes enter a turn, within the reserved context
  share (pure ranking + chunks);
- ``store.py``    — the side effects: write (moderation, caps, embedding),
  recall for a turn, erasure, departures, nightly consolidation;
- ``extract.py``  — notes proposed when a conversation falls asleep (one
  grouped ``memory_extract`` call), written through ``memory.remember``;
- ``actions.py``  — the native actions ``memory.remember`` / ``forget`` /
  ``list``.
"""
