# Moddy — Quote as image

> Code: [`cogs/quote.py`](../../cogs/quote.py) (menu),
> [`core/tools/quote_text.py`](../../core/tools/quote_text.py) (text),
> [`core/tools/quote_image.py`](../../core/tools/quote_image.py) (picture and GIF).
> Linear: MDY-246.

## What it does

Right click on a message → *Apps* → **Quote as image** (`Citer en image`). Moddy
answers with a 1200 × 630 GIF, and nothing around it: the author's avatar in
black and white fading into the dark with film grain moving over it (20 frames,
looping), the message on the right, then `- name | server , date` and
`@username`. Same look as Manage's quote.

- Public by default; private when the member set private answers in
  `/preferences`.
- 5 quotes per minute per user.

It works in servers, DMs and group DMs, with Moddy installed on the server or on
the user. It takes the message-menu slot of the former `AI text tools`
(`/fix`, `/rephrase` and `/summarize` are unchanged): Discord allows 5 message
menus per app.

## The text

| In the message | On the picture |
|---|---|
| User, role, channel mentions | `@name`, `@role`, `#channel` (a channel hidden from who quotes stays `#channel`) |
| Timestamps, `</command:id>` | date, `/command` |
| Markdown | removed (`snake_case`, links and `2 * 3` stay) |
| `\|\|spoiler\|\|` | written, and the GIF is sent as a spoiler |
| Custom emojis | drawn (Discord CDN) |
| Unicode emojis | drawn with [Twemoji](https://github.com/jdecked/twemoji) (CC-BY 4.0), fetched from jsDelivr |
| Long messages | smaller text, then cut with `…` (600 characters at most) |

Only the message's own text is used: no option edits it, a quote cannot be
invented. A message with no text is refused. A message written in a script the
font (Inter) lacks — Japanese, Arabic… — is refused rather than drawn with
letters missing; a lone unknown symbol is dropped.

## Not included

No slash command, no `!command`, no server setting: servers can restrict the
menu in *Server settings → Integrations*.
