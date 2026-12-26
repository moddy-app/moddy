# Recruitment: conditions, grade, closing, redesign

## Done
- Verifiable and custom conditions (`core/recruitment/requirements.py`,
  `services/recruitment_requirements.py`), checked again at submission.
- Optional staff grade on acceptance; no self-decision; `staff_role_above_you`
  through `authorize_change`.
- Automatic closing (date, places), expiry of unanswered applications, withdrawal.
- `scale` questions, question help, 10 × 10 forms, several steps per forum message.
- Announcement, apply card, forum post, DMs and `/config` redrawn (a position is
  now Presentation / Conditions / Form / Applications).

## Notes
- The status CHECK of `recruitment_applications` is replaced at startup.
- Icons to provide: `help` (not verified), `check_box_outline_blank` (to confirm).
- `cogs/recruitment.py` now declares `HELP_CATEGORY` (a test was already failing without it).
