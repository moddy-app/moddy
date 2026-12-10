"""Custom shades (PLAN §2, §7 bis, §8.3, P2-09).

- ``review.py``: the sheet / rules / avatar checks (moderation, bypass check,
  SafeSearch), all fail-closed; a refused sheet is never stored;
- ``rules.py``: the server's stricter rules (pure: bounds, prompt block);
- ``resolve.py``: which shade speaks in a server and its rules, from a bounded
  in-process cache and Redis (never SQL on the message path);
- ``manage.py``: create / edit / deploy / undeploy / delete a shade, set the
  rules (owner and Manage Server rights, premium rule);
- the identity change itself is ``shades/incarnation.py``.

Nothing here is imported when the bot starts (import RAM budget).
"""

#: Shades one user may own.
MAX_SHADES_PER_OWNER = 5
