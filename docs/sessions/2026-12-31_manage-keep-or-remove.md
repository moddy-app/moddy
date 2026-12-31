# Transfer from Manage: when Manage can be removed

- **Done**: the `/config` transfer screen says to keep Manage while modules still run on it (named), and that it can be removed once everything moved. The arrival message carries the same advice in its "not ready yet" line. 5 locales.
- **Files**: `modules/configs/manage_migration_config.py`, `locales/*.json`, `tests/manage_migration/test_config_screen.py`.
- **Decision**: "you can remove Manage" only shows when nothing is left: no module later, to choose, failed or pending, and none that Moddy does not take over.
