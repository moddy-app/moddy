"""Message vault: encrypted, erasable history of message contents for the logs.

Pure core (no Discord, no database): snowflake arithmetic, the key hierarchy,
the record payload and the packet format. The service that captures messages,
talks to PostgreSQL and stores packets on Discord lives in
``services/message_vault_service.py``.

See docs/features/MESSAGE_VAULT.md.
"""
