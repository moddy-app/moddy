"""A fake Discord the real bot can run on: no token, no network.

Shared by ``devtools.wash`` (random torture) and ``devtools.board`` (screens of
the running bot). Only the network is replaced: the bot, discord.py, the views
and the PostgreSQL queries are the real ones. See docs/guides/WASHING_MACHINE.md.
"""
