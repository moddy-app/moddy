# /someone

**Done**: `/someone` (guild only) answers publicly with the mention of a random
member, as plain text (asked by the owner: no Components V2, no embed).

**Who can be picked**: people who already wrote a message, are still in the
server and can see the channel. Bots, webhooks and join messages do not count.

**Decisions**
- The member cache is not usable: discord.py does not cache message authors, and
  guilds are not chunked. (The docstring of `utils/members.py` says otherwise.)
- Discord's `GET /guilds/{id}/messages/search` covers the whole history, so no
  table and no personal data stored. Authors of 3 to 6 random moments are
  mixed, each counting once, and the last 10 people drawn in the server are
  avoided (in memory), so the same talkative members do not always come out.
- Search refused or index not ready: last week of the channel, sampled with
  10 blocks of 100 messages (now + 9 random moments), not read in full.

**Files**: `cogs/someone.py`, `tests/test_someone.py`, `locales/`, `CLAUDE.md`.

**To check live**: the search endpoint was only tested with fakes. No cooldown.
