# Team link previews, grouped list, download links, staff Team panel

Branch `feature/team-page` in the four repositories.

## Done

- Website: Discord component embeds for `/team` and `/team/<name>` (the latter
  through `proxy.js`), team list grouped by department, icon list read correctly
  on a Windows checkout (`site/_data/iconFont.js`).
- Bot: the "Download" line of `/user`, `/avatar` and `/emoji` is translated; the
  `/user` links no longer carry two `?size=` (`tests/test_download_links.py`).
- Backend: `GET|PUT|DELETE /staff/team`, Admins only (`app/staff_team.py`,
  `app/routers/staff/team.py`).
- Dashboard: "Team" tab in the staff panel (`components/staff/team-panel.tsx`).
- Backend security fix: `PATCH /staff/users/{id}` and `/staff/guilds/{id}` let
  any staff member set any attribute. They now ask for the bot's permission per
  attribute (`app/staff_attributes.py`); `DEVELOPER`, `TEAM`, `BLACKLISTED` and
  unknown ones are refused. The dashboard calls neither route.

## Decisions

- No automatic "member since" date: accounts may predate the person's arrival.
- The backend writes `staff_permissions` itself: in production it cannot reach
  the bot. Rules are copied from the bot's commands.
- The developer team is read from Discord, not from the `DEVELOPER` attribute,
  which `PATCH /staff/users/{id}` lets any staff member write.

## Follow-ups

- A member's link preview needs `GET /public/team/{slug}` deployed.
- The Team tab was drawn with made-up data; saving from a signed-in session is
  covered by tests only.
