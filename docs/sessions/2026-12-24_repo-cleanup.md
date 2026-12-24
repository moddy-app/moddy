# Repository cleanup: feature cores moved to `core/`

## What was done
- The 11 feature packages that sat at the repository root moved, unchanged, to `core/`:
  `activity`, `aidetector`, `automod`, `bumpreminder`, `channelmod`, `economy`, `levels`,
  `massactions`, `messagevault`, `serverlogs`, `tools`. Every import, doc link and
  `python -m` command was updated (`from automod.x` → `from core.automod.x`).
- The hand-run scripts in `tests/` moved to `devtools/scripts/` with plain names.
- Deleted: the `pglast` wheel (8 MB, committed by accident in #441, used nowhere) and
  `schemas/` (it imported a missing `schemas/internal.py`, so it could not be loaded, and
  nothing used it).
- `*.whl` is git-ignored; `CLAUDE.md` has a new rule 16 and an updated tree.

## Decisions
- Not in `modules/`: `ModuleManager` imports every file there as a server module, and
  names would collide (`modules/levels.py` / `levels/`).
- Infrastructure stays at the root (`actions`, `db`, `gateway`, `internal_api`, `minibots`,
  `moddy`, `notifications`, `staff`, `stats`), as do `main.py` and `python -m minibots.main`,
  which Railway starts.
- No compatibility shims: an old import fails at once instead of loading a module twice.
- Logger names (`moddy.automod.*`), i18n keys, action ids and custom_ids are unchanged.
- Older session logs and `docs/archive/` keep the paths of their time; only their links were fixed.

## Follow-ups
- Branches opened before this change must merge `main`, then prefix their own new imports
  with `core.` and move any new core they add at the root.
