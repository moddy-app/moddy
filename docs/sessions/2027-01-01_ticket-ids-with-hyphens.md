# Ticket ids with hyphens

- **What**: the ticket, panel and modmail dynamic items accept `-` in panel and category ids.
- **Why**: Brocoli wrote configs with readable ids (`support-panel`). discord.py refused the
  `custom_id`, so `refresh_all_panels` crashed and no panel of that server was posted.
- **Files**: `utils/ticket_views.py`, `utils/modmail_views.py`, `modules/configs/tickets_*.py`,
  `tests/test_tickets.py`.
- **Follow-up**: servers already configured this way must save their tickets config once (or have
  their panel refreshed) for the panel to appear.
