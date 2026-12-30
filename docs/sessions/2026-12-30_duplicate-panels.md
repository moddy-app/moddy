# Panels left behind after a dashboard save

## What was done
- `ModuleBase.on_config_replaced(previous)`: new hook, called by `reload_module` with
  the config the live instance held.
- Tickets: a panel removed, switched off or moved from the dashboard loses its message
  (the clean-up already existed in `after_config_change`, now shared).
- AltGuard: a gate moved to another channel no longer leaves its old panel.

## Why
The new config no longer names the old message, so nothing took it down. The other half
of the bug (an outdated `message_id` sent back by an open dashboard page) is fixed in
`website-backend`, same day.

## Known limits
- A save landing right after a restart has no previous config to compare with.
- Panels already orphaned are not cleaned up.
