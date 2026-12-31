# 2026-12-23 — Bans temporaires (MDY-176)

## Fait

- `/untempban` et `!untempban` : action `moderation.untempban` (ban temporaire
  seulement), case révoquée, MP avec invitation et raison. Autocomplétion des
  bans temporaires du serveur.
- Correction : un ban temporaire suivi d'un ban définitif (ou plus long) était
  débanni à la première échéance. L'expiration et la révocation depuis le
  dashboard vérifient d'abord les autres bans actifs
  (`db.list_active_bans`).

## Fichiers

`services/moderation_actions.py`, `services/expiration_notifier.py`,
`utils/expiration_views.py`, `utils/text_moderation_views.py`,
`cogs/moderation_commands.py`, `cogs/text_moderation.py`,
`db/repositories/moderation.py`, locales (5 + 32 noms de commande), docs, tests.

## Décisions

- `untempban` n'est plus un alias de `!unban` : il a son propre sens (demandé).
- Plusieurs bans sur une même personne : le plus long gagne. Pour raccourcir un
  ban définitif, le lever puis en remettre un temporaire.

## Limites et suites

- Un débannissement refusé par Discord à l'échéance n'est pas réessayé.
- Le point QA « tempban importé depuis Manage » dépend de MDY-159 (import), pas
  commencé ; l'expiration ne dépend que de `expires_at`.
- Aperçus faits en HTML (Playwright absent) : `previews/untempban-*.html`.
- L'icône `check` n'a pas de version `_dark` : invisible en thème clair sur les
  confirmations de sanction (existait avant).
