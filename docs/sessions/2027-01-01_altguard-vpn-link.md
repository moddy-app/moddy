# AltGuard: staff link that accepts a VPN

**Why.** A member in Russia could not verify: without a VPN the connection to
`verify.moddy.app` is cut, with one AltGuard refuses it.

**Done.** `mod.altguard.link <user> <guild>` (and its button on the `/team user` and
`/team server` cards, *Moderation*) asks the service for a link
(`POST /altguard/vpn-link`) that accepts a VPN and checks everything else.

**Files.** `staff/commands/mod/altguard/link.py`, `services/altguard_client.py`,
`staff/framework/layout.py`, `minibots/staff.py`, `utils/altguard_views.py`
(`parse_expiry` is now public), the 5 locales, `tests/test_altguard_vpn_link.py`.

**Decisions.**
- The website collects the consent: the staff cannot give it for the member.
- The link works for one account, until a verdict or 24 h.
- Shown in a code block: easy to copy, no link preview.
- Also allowed on the mini-bots, for a gate the AltGuard bot runs.

**Follow-up, same day.** The command answered "Unknown Command" when typed: it was
missing from `TYPED` (`staff/framework/typed.py`), and a typed action needed a space
(`mod.altguard link`). It is now listed, and the router accepts the dot for every
typed action. The first tests called the command directly; the new ones go through
`on_message`.

**Deployment.** The AltGuard service first; before that the command answers
`unexpected_status`.
