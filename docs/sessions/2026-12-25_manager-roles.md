# Supervisor roles replaced by three manager roles

## Done
- `Supervisor_Mod`, `Supervisor_Com`, `Supervisor_Sup` removed; `Product_Manager`,
  `Team_Manager`, `Community_Manager` added (bot, backend, website, dashboard).
- The bot renames the stored roles and their permissions when it connects.

## Decisions (asked to the owner)
- `Community_Manager` takes the communication lead's rights, `Team_Manager` the
  moderation and support leads' rights, `Product_Manager` is a badge only.

## Follow-ups
- The new badge pictures (square versions) were not provided yet. The three new
  roles show no badge until their files are in `assets/emojis/staff/` (bot) and
  `site/images/badges/` (website), and the other badges keep the old drawing.
- Deploy the bot before or with the backend: the backend only knows the new names.
