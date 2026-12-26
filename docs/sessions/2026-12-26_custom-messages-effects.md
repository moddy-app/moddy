# Custom messages: buttons that act, another sender, dashboard only (MDY-199)

## What was done
- **Effects** on buttons, select options and "…" menu actions: give / remove /
  switch roles, write in a channel, open a ticket (`custom_messages.press`,
  `services/custom_message_effects.py`), with or without a reply.
- **Frames**: `framed: false` and `container` blocks (several frames, blocks
  outside any frame). `disabled` buttons. 40 components instead of 30.
- **Sender**: a name and a picture, posted through a webhook of Moddy
  (`custom_messages.webhook_id`).
- **`/message` only links to the dashboard** (asked by the owner): the modal,
  the preview, the drafts table and its buttons are gone. None of it was on `main`.
- Texts in 5 locales, docs, tests.

## Decisions
- An author only hands out roles they could give by hand, and never a role with
  management or moderation permissions. Checked again at each click.
- An edit only checks the effects it adds.
- Another name needs Manage Webhooks from the author too: that is what Discord
  asks to speak under any name.
- A click that only shows a reply does not go through an action (a plain read,
  no audit row per click); one that acts does.

## Known limits
- Discord does not report a second choice of the **same** select option: a menu
  that switches a role needs another choice in between. Buttons do not have this.
- Deploy order: bot, backend, dashboard.
