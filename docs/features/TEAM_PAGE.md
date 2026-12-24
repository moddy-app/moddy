# Team pages (moddy.app/team)

`moddy.app/team` lists the Moddy team from the staff roles, and every member has
a page of their own, `moddy.app/team/<name>`.

## Who has a page

Anyone with a staff role, badge-only roles included. The page exists as soon as
the role is given (avatar, name, badges) and disappears with the last role. What
the member wrote is kept and comes back if they return.

## Editing: `/team page`

The card shows the page's address and content; **Edit** opens a modal with four
fields. `@Moddy t.page` works too.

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

- A member edits their own page. A **Manager** can edit the page of someone
  below them (`/team page user:@…`), which is how members whose only role is a
  badge (no staff command) get one filled.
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
