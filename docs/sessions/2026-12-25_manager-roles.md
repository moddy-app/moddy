# Supervisor roles replaced by three manager roles

## Done
- `Supervisor_Mod`, `Supervisor_Com`, `Supervisor_Sup` removed; `Product_Manager`,
  `Team_Manager`, `Community_Manager` added (bot, backend, website, dashboard).
- The bot renames the stored roles and their permissions when it connects.

## Decisions (asked to the owner)
- `Community_Manager` takes the communication lead's rights, `Team_Manager` the
  moderation and support leads' rights, `Product_Manager` is a badge only.

## Follow-ups
- The new square badges were cut from the owner's screenshot (about 60 px,
  brought back to 128 px). Replace them with the original files when available.
- An emoji already uploaded under the same name is not redrawn by the bot: delete
  it, or upload the new pictures with `d.jsk`, then restart.
- `Team_Logo.png` is the other Team drawing, kept but not used.
- Deploy the bot before or with the backend: the backend only knows the new names.
