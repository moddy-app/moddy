# Staff messages, icons and application form (MDY-196, MDY-287)

- Every Team / Recruitment message redrawn: labelled lines, buttons outside, server named once.
- `utils/staff_icons.py` + `assets/emojis/team`; module icon is the crossed tools.
- `/rank`, `/derank`: role select, change deduced (`deduce`). Shared roles screen in `/config`.
- Recruitment: seven question types with settings, custom conditions apart, form link on the dashboard.

Not tested on a real Discord server. Deploy: bot, backend, dashboard, website.

## Second design pass

- Answers of an application: one text per question, the answer quoted under it, "No answer" when blank.
- Apply card: what Moddy checked and what is left to confirm are two blocks.
- The person's picture on rank logs and absence cards. New white icon `team_conditions` (Material `rule`).
