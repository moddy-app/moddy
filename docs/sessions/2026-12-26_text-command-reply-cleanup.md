# Deleting a typed command deletes its answer

## Done
- `actions/adapters/text/replies.py`: answers (replies, follow-ups, errors, "Open"
  card) are tracked per typed message, in memory and Redis (7 days), and deleted
  when the message is (single or bulk).
- CLAUDE.md rule 17: every command also works typed.
- Checked `/someone` typed (fake Discord objects).

## Limits
- A message a command posts with `channel.send` stays.
- An answer published after clicking "Open" is not tracked.
- Deletions made while the bot is offline are not seen.
