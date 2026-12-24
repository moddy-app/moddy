# Team pages (moddy.app/team)

`moddy.app/team` lists the Moddy team from the staff roles, and every member has
a page of their own, `moddy.app/team/<name>`.

## Who has a page

Anyone with a staff role, badge-only roles included. The page exists as soon as
the role is given (avatar, name, badges) and disappears with the last role. What
the member wrote is kept and comes back if they return.

## Editing: `/team page`

The card shows the page's address and content; **Edit** opens a modal with five
fields, **Remove banner** appears when there is one. `@Moddy t.page` works too.

| Field | Rules (`core/teampage/profile.py`) | Empty |
|---|---|---|
| Page address | 2–32 of `a-z 0-9 - _`, not `member` / `index` | the Discord username |
| Displayed name | 40 characters | the Discord name |
| Text | 600 characters, plain text | no text |
| Links | 5 lines `Name \| https://…`, `https` only, no `user@host` | no link |
| Banner | picture up to 8 MB, cropped to 1500 × 600 JPEG, metadata dropped | unchanged |

- A member edits their own page. A **Manager** can edit the page of someone
  below them (`/team page user:@…`), which is how members whose only role is a
  badge (no staff command) get one filled.
- An address cannot be another page's address or another member's username.
- A refused field is reported; the others are saved. Refused links never erase
  the stored ones when none of the new lines is valid.
- The card's buttons are persistent (`moddy:staffpage:card:…`), usable only by
  whoever opened the card, and the right to edit is checked on every click.

Everything on a page is **public**.

## Storage and serving

`staff_profiles` (one row per member) is written by the bot and only read by the
backend:

| Route | Answer |
|---|---|
| `GET /public/team` | the members, each with its `slug` |
| `GET /public/team/{slug}` | name, username, avatar, roles, `bio`, `links`, `banner_url` |
| `GET /public/team/{slug}/banner` | the JPEG |

The username always opens a member's page and wins over an address chosen by
someone else. Profiles are read on every request, so an edit shows at once (the
browser may keep the answer 60 s).

The website serves one static page for every name (`rewrites` in `vercel.json`)
and fills it in the browser.
