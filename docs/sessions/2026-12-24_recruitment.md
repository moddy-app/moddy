# 2026-12-24 — Recruitment system (MDY-196)

Branch `feature/recruitment` in the four repositories.

## Done

- **Bot**: module `recruitment` (announcement, up to 10 positions with their own
  forms, roles and forum), actions `recruitment.apply` / `decide`, forum post,
  accept/refuse with reason, decision by DM and e-mail, `/config` screens,
  `/recruitment` for the module's administrator roles, retention purge.
- **Backend**: `/recruitment/{guild}/…` (dashboard) and `/jobs/{guild}/{slug}/{user}`
  (website form), module spec, two table models.
- **Dashboard**: module configuration pages and applications list / detail.
- **Website**: `/job/{server}/{position}/{member}`, sharing its style with the
  appeal page (`css/flow-page.css`, `utils/flow-cards.ts`). One-line fix so the
  icon subset is built on a Windows (CRLF) checkout.

See [docs/features/RECRUITMENT.md](../features/RECRUITMENT.md).

## Decisions

- Recruiters without Manage Server get a dashboard limited to the applications of
  their positions; the bot, which knows the roles, answers who may see what.
- The administrator roles get `/recruitment`, since Discord hides `/config` from
  them. Only Manage Server chooses those roles.
- Two options kept from the ticket: a role given on acceptance, and a retention
  period. No delay before applying again.

## Checked

- Test suites of the bot and backend, type check and lint of the dashboard,
  build of the website.
- Dashboard and website screens looked at with a fake API. Discord messages drawn
  as HTML previews (Playwright is not installed, so no PNG).
- **Not** tried end to end with a real Discord server.

## Follow-ups

- Module icon: `person_add` (white) and `person_add_dark` (black) to upload.
- Announcement images are `https` links, not uploads.
- The retention purge does not delete forum posts.

## Design pass on the Discord messages

- Positions (announcement and `/config`) are block quotes, with status dots.
- Application post: `assignment` icon, status icon, the reason quoted instead of in backticks.
- Answer cards: step counter, `###` step title, separator.
- Decision DM: separated sections and a button to the application page.
- `/config`: move / hide / delete are in a "…" menu (`moddy:recruitment:cfg:menu:…`).
- Still without an icon: the module itself (`person_add` proposed, uploads awaited).

## /config in French

- The main `/config` menu showed `MODULE_NAME` (English) for every module; it now
  uses `modules.<id>.name`.
- French names translated: rôle automatique, restauration des rôles, mode lent
  adaptatif, inter-serveur, MP de bienvenue.

## Recruitment icon

- `PERSON_ADD` (Material `person_add`) is the module icon, and replaces the
  Member applications `assignment` icon on the apply card and application post.
- **Before merging:** the ids in `utils/emojis.py` are the TEST application's.
  Upload `person_add` and `person_add_dark` to Moddy's production application and
  replace the two ids; the production bot cannot use another app's emojis.
