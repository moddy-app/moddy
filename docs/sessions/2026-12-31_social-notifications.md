# Social notifications: speed, content types, new variables

Tickets MDY-188, MDY-204, MDY-256, MDY-257, MDY-258, MDY-259. Goes with the same branch in
`moddy-feeds`, `website-backend` and `dashboard`.

## Done
- **Speed**: events are dispatched side by side (20) and so are the messages (15), instead
  of one after the other. One `[Social] delivered` log line per event with the publication,
  detection and send dates. RSS is requested every 60 s for everyone.
- **Content types**: `social_subscriptions.content_types` (`{}` = all), a select on the add
  and manage screens for YouTube, shown in the list when filtered, accepted from the
  dashboard's tasks. The default text and the button follow the type.
- **Variables**: `{description}`, `{duration}`, `{type}`, `{thumbnail}`, `{game}`,
  `{viewers}`, `{image}`, `{author_url}` (`core/social/message.py`).
- **Transfer from Manage** keeps the YouTube filter and `{game}`.

## Decisions
- Everything checked is stored as `{}`: a type added later is announced without a migration.
- Only YouTube has a choice; the other platforms publish a single type.
- The description is limited to 500 characters and its markdown is escaped, because it is
  written by someone outside the server.
- `{timestamp}` now reads the ISO date sent by the service; it used the send time before.
- A ping can only reach the subscription's roles (any role mention in the text passed before).

## Files
`core/social/`, `modules/social_notifications.py`, `modules/configs/social_notifications_config.py`,
`cogs/social_notifications.py`, `services/feeds_client.py`, `db/base.py`,
`db/repositories/social.py`, `core/managemigration/converters/social.py`,
`services/manage_migration_appliers/social.py`, `locales/`, tests, docs.

## Follow-ups
- The default texts are English on every server, while the button follows its language.
- Not measured in production: read the `[Social] delivered` lines after the deployment.
