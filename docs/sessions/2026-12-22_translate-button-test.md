# Translate button: fix the outdated default-enabled test

## What was done
- `TestDefaultEnabled` still expected the `translate_button` module to run on a
  server with nothing stored. The module has been opt-in since #426, so the
  test failed on `main`.
- Replaced by `TestOptIn`: off when nothing is stored (a state change alone is
  refused with `not_configured`), on once configured, paused and resumed.

## Files modified
- `tests/test_translate_button.py`

## Decisions
- Test only: the module's behaviour matches `docs/features/TRANSLATE_BUTTON.md`.

## Follow-ups
- None. The full test suite passes.
