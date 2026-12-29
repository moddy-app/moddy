# Decision e-mail showing `[modules.recruitment.dm.accepted_body]`

The redesign of 27 December (`620e6fc3`) stopped using `accepted_body` /
`refused_body` in the DM card and removed both keys, but the notification's
uniform content (e-mail, dashboard, staff preview) still reads them. The card on
Discord was unaffected, so only the e-mail showed the raw key.

- Both keys restored in the five locales, with their earlier wording.
- Tests cover the keys and the content body.

E-mails already sent keep the raw key.
