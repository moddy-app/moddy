# Counting: goal, weekly role, gains, member card

## Done

- `counting` is an activity source: XP / money per right number in Levels and
  Economy (off by default).
- Server goal with a progress bar in `/counting` and an announcement.
- Weekly leaderboard (Monday 00:00 UTC) and a role for the best counter.
- `/counting member:` card (scores, ranks, next milestone).
- Giveaway condition `counted`.
- Every counting card redrawn like `/leaderboard`.
- Fixed: the `/counting` command translation was stored at the wrong place in
  the 32 command locales and never applied.
- Backend and dashboard: `goal`, `weekly_role_id`, the new source.

## Decisions

- Sums (`6*7`) are not accepted, as asked.
- The posted number no longer takes the colour of the member's name: the accent
  now tells the milestone (yellow hundred, green goal).
- The weekly role is claimed in the database before being given; nothing is
  claimed while it cannot be given.

## Follow-ups

- Calendar icon added (`assets/emojis/counting`), drawn with Pillow from the
  Material `calendar_month` shape; accepted by the owner.
- Not tried live on Discord.

See `docs/features/COUNTING.md`.
