# Server logs: kicks and leaves of uncached members

**Report**: 50 members kicked, 5 logged.

**Cause**: the logs listened to `on_member_remove`, which discord.py only fires
for cached members. Guilds are not chunked at startup, so most are not cached.

**Fix**: `cogs/logs.py` listens to `on_raw_member_remove` (every departure, once);
`core/serverlogs/listeners/members.py` accepts a bare user and leaves out the
join date and roles when unknown. Tests in `tests/test_logs.py`, `LOGS.md` updated.

**Follow-ups (same cause, not changed)**
- `on_member_remove` is also used by AltGuard (Moddy side), statistics
  (`member.leave`), tickets (author left), activity (invitations), bump
  prospects and Auto Restore Roles (which needs the roles, so a raw event is
  not enough there).
- Timeouts and role changes of uncached members are not logged
  (`on_member_update` has the same limit).
