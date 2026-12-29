# Team pages (moddy.app/team)

`moddy.app/team` lists the Moddy team from the staff roles, and every member has
a page of their own, `moddy.app/team/<name>`.

## Who has a page

Anyone with a staff role, badge-only roles included. The page exists as soon as
the role is given (avatar, name, badges) and disappears with the last role. What
the member wrote is kept and comes back if they return.

## Editing: **My page** on `/team members`

The card shows the page's address and content; **Edit** opens a modal with four
fields.

| Field | Rules (`core/teampage/profile.py`) | Empty |
|---|---|---|
| Page address | 2–32 of `a-z 0-9 - _`, not `member` / `index` | the Discord username |
| Displayed name | 40 characters | the Discord name |
| Text | 600 characters of markdown (see below) | no text |
| Links | 5 lines `Name \| https://…`, `https` only, no `user@host` | no link |

The **text** is read as Discord markdown by the website: bold, italic, underline,
strikethrough, spoilers, code, headings, `-#` small text, lists, quotes, links
(`https` only), and also tables. Raw HTML is shown as text and pictures are not
loaded.

The **banner** is not typed: it is the one of the member's Discord profile. Without
one, the website shows the Moddy mark on the theme's colour.

- A member edits their own page and **nobody else's**, Managers included.
  Members whose only role is a badge open no staff command, so their page keeps
  the avatar, name and badges only (what was already written stays).
- An address cannot be another page's address or another member's username.
- A refused field is reported; the others are saved. Refused links never erase
  the stored ones when none of the new lines is valid.
- The card's button is persistent (`moddy:staffpage:card:…`), usable only by
  whoever opened the card, and the right to edit is checked on every click.

Everything on a page is **public**.

## Storage and serving

`staff_profiles` (one row per member) is written by the bot and only read by the
backend:

| Route | Answer |
|---|---|
| `GET /public/team` | the members, each with its `slug` |
| `GET /public/team/{slug}` | name, username, avatar, roles, `bio`, `links`, `banner_url` (Discord CDN or `null`) |

The username always opens a member's page and wins over an address chosen by
someone else. Profiles are read on every request, so an edit shows at once (the
browser may keep the answer 60 s). A new Discord banner or avatar takes up to 15 minutes
(the team cache, then the Discord profile cache).

The website serves one static page for every name (`rewrites` in `vercel.json`)
and fills it in the browser.

## The list

`/team` groups people by department, highest first: Leadership (`Admin`,
`Manager`, `Team_Manager`), Development (with `Product_Manager`), Moderation,
Support, Communication (`Community_Manager`, with `Docs`), Team (the other
badge-only roles). A person is listed once, in the highest one their
roles reach (`site/src/pages/team-page.ts`).

## Link previews

A link to `/team` or `/team/<name>` shows a Discord component embed
(`site/eleventy-helpers/discord-embed.cjs`): banner, avatar, roles, the start of
the text and the member's links. The list's preview is written into the page at
build time. A member's page is filled in the browser, which Discord does not
run, so `site/proxy.js` builds their preview from `GET /public/team/{slug}` and
serves it to Discord only; anyone else, or any failure, gets the normal page.
Discord limits the payload to 3000 bytes: the text is shortened until it fits.

## Managing the team from the panel

The dashboard's staff panel has a **Team** tab for Admins (`/staff?tab=team`,
backend routes `/staff/team`): add someone by Discord ID, give or remove roles,
set the permissions of each role, remove them from the team. It follows the
rules of `m.rank`, `m.staff` and `m.unrank`: nobody edits
themself, a peer, someone higher or the developer team, and only the developer
team gives or removes `Admin` and `Dev`. The tab opens for a stored `Admin`,
which the developer team does not get by itself. The backend keeps a copy of those rules
(`app/staff_team.py`): **change both sides together**. Page contents are still
edited with `t.page`, and changes made from the panel do not reach the bot's
technical logs.

`t.page`, `m.staff`, `m.rank` and `m.unrank` are not typed commands: they are
buttons of the `/team` cards (**My page** and **Add somebody** on `/team members`,
**Team** on a user's card). See [STAFF_SYSTEM.md](../guides/STAFF_SYSTEM.md).
