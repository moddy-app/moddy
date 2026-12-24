"""Server backups core (pure: no Discord call, no database).

``elements``  what can be saved / restored, and the permissions it needs
``code``      backup codes, Discord template links, button references
``snapshot``  raw Discord objects -> the versioned stored snapshot
``template``  a Discord server template -> the same snapshot
``plan``      snapshot + server as it is now -> what a restoration would do
``remap``     ids of one server -> ids of another, inside a module config

The Discord side is ``services/server_backup_service.py``.
See docs/features/SERVER_BACKUPS.md.
"""
