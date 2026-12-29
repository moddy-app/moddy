# Recruitment icon showing as `:person_add:`

`PERSON_ADD` held the id of the **test** application's emoji (noted in
`2026-12-24_recruitment.md` as to be replaced before merging). Production
already had `person_add` / `person_add_dark`, uploaded for temporary voice.

- `PERSON_ADD` now uses that id, `TEMP_VOICE_INVITE` is the same constant.
- The test application's `person_add_dark` is gone from `DARK_VARIANTS`.
- A test refuses an emoji name declared twice.

A posted announcement keeps the old id until the next save in `/config` →
Recruitment.
