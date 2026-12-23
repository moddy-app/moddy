# Message preview

`devtools/preview` draws a Moddy message as the Discord client would and writes
it as a PNG. It starts from the **real code**: the view, embed or modal is
serialised by discord.py, and that payload is drawn.

No bot running, no Discord token, no database.

**When to use it: every time a message is created or changed** (`CLAUDE.md`,
rule 15). Look at the pictures, fix, draw again, then give them with your work.

---

## 1. Install (once)

```bash
pip install -r requirements.txt -r requirements-dev.txt
```

```bash
python -m playwright install chromium
```

In a Claude Code cloud session the browser is already there: skip the second
command.

The first run needs Internet: it downloads Discord's fonts, the emojis and the
images, and keeps them in `.cache/discord-preview/`. Afterwards `--offline`
works for everything already seen.

## 2. Use

```bash
python -m devtools.preview "utils.components_v2:create_error_message('Oops', 'Something is missing')"
```

```bash
python -m devtools.preview "utils.embeds:ModdyEmbed.create(title='Hello', description='An embed')"
```

Two files come out, `previews/<name>.dark.png` and `previews/<name>.light.png`
(git-ignored: do not commit them). Their paths are printed; warnings (unknown
emoji id, missing image) go to stderr and must be dealt with.

The names of the icons drawn are listed on stderr too. Go through them: an icon that does not
clearly mean what it shows is removed, and a better one is proposed to the user by name
(`CLAUDE.md`, rule 3).

### Targets

| Target | Meaning |
|---|---|
| `package.module:EXPRESSION` | Python expression evaluated with the names of that module |
| `file.py:EXPRESSION` | Same, from any file (handy for a throwaway script) |
| `payload.json` | A raw payload: message, modal, or a single component |

Emojis Moddy uploads itself (`assets/emojis`, the checklist icons for instance) are drawn from
their file.

The expression gives a `LayoutView`, a `View`, a `Modal`, an `Embed` (or a list
of embeds), a text, a dict of `send()` arguments
(`{"content": …, "embed": …, "view": …, "file": …}`), or a list of those, drawn
as several messages. A class or a function without argument is called, a
coroutine is awaited.

Besides the names of the module, an expression can use `discord`, `ui`,
`locale` (the value of `--locale`), `now`, `names` and inert stand-ins with
plausible values: `bot`, `guild` (300), `user` / `member` (200), `channel`
(400), `role` (500), `interaction`. An attribute they do not define is `None`.

When the setup is longer than one expression, write a small file, for instance
in the git-ignored `previews/` folder:

```python
# previews/welcome.py
from modules.configs.welcome_config import WelcomeConfigView

def filled(locale="fr"):
    message = {"id": "m0", "channel_id": 400, "message": "Hello {user}", "enabled": True}
    return WelcomeConfigView(locale, {"channel": [message]}, {"channel": "active"})

def empty(locale="fr"):
    return WelcomeConfigView(locale)
```

```bash
python -m devtools.preview "previews/welcome.py:filled(locale)" -l fr --ephemeral --command config
```

### Options

| Option | Effect |
|---|---|
| `-o PATH` | Output path, without extension |
| `-t dark\|light\|ash\|onyx` | Theme, repeatable (default: dark and light) |
| `-l fr` | Language of the message (`locale`) and of the client's own texts |
| `-w 420` | Width of the chat: `420` is close to a phone, default `760` |
| `--command config` | "Jules used /config" line above the message |
| `--ephemeral` | Ephemeral answer ("Only you can see this") |
| `--expand` | Every Collapsible open |
| `--open N` | The Nth visible select or "…" menu, open |
| `--reveal` | Spoilers shown |
| `--icons white` | Light theme with the white icons: a **public** message Moddy posts by itself (log, panel, welcome). Default `auto`: `_dark` icons, what a light-theme user gets ([ICON_THEME.md](ICON_THEME.md)) |
| `--name user:1=Jules` | Name behind a mention; also `role:2=Mods:#e67e22`, `channel:3=general` |

From Python: `from devtools.preview import render`, then
`render(view, "previews/name", locale="fr")`.

## 3. What to draw, what to check

Draw **every state the change touches**: empty, filled, paused, error, longest
texts; in French and in English; once at `-w 420`; and each menu whose options
changed with `--open`.

Then look at the pictures, really:

- the icon is there, is the right one, and is readable on both themes;
- the title follows `### <icon> Title`, the hierarchy is clear at first glance;
- nothing is cut, duplicated, misaligned or left over (`{placeholder}`, i18n key,
  raw id, stray markdown);
- the primary action stands out, destructive ones are red or in the "…" menu;
- the screen looks like the neighbouring ones ([DESIGN.md](DESIGN.md)).

## 4. How faithful is it

Sizes, spacing, colours of the four themes and layout rules come from Discord's
desktop client (December 2026). The fonts are Discord's own (gg sans, gg mono)
and Unicode emojis are Twemoji, as in the client. Drawn: every message component (action row, buttons,
the five selects, section, text, thumbnail, gallery, file, separator,
container, Collapsible, "…" menu), every modal component (inputs, selects,
radio, checkboxes, file upload, colour picker), embeds, attachments, spoilers
and Discord's markdown including code colours.

It has not been compared pixel by pixel with a capture of the client: if you
spot a difference, fix it here (section 5).

Known differences:

- a still picture: animated emojis and GIFs show their first frame;
- desktop client only: a narrow width shows the wrapping, not the mobile
  app's own look;
- the clock is fixed (15 January 2026, 14:30 UTC), so the same code always
  gives the same picture;
- dates are written in French or English, whatever other language is asked,
  like the texts of the client itself (Moddy's own texts do follow `--locale`);
- code colours come from Pygments, which may split some languages differently;
- a link in a plain message does not unfold into a preview;
- Discord's own limits (text lengths, required fields) are only checked as far
  as discord.py checks them when the view is built.

## 5. Maintain it

| File | Role |
|---|---|
| `targets.py` | Command line target → object, stand-ins |
| `payload.py` | Object → payload |
| `components.py` | Payload → HTML, one method per component type |
| `markdown.py`, `highlight.py` | Discord markdown, code blocks |
| `style.css`, `themes.json` | Look of the client; colours per theme |
| `icons.py`, `context.py` | Client icons; client texts, names, clock |
| `assets.py` | Downloads and cache; `AVATAR_URL` is Moddy's logo |
| `page.py` | Page, layout script, screenshot, `render()` |

- **New Discord component**: add a method in `components.py`, its rules in
  `style.css`, a line in `tests/test_message_preview.py`. Until then the tool
  draws a red "Unsupported component" box and warns.
- **Discord changed its look**: read the new values in the client's own
  stylesheet (browser developer tools) and correct `style.css` / `themes.json`.
- **Never commit gg sans / gg mono**: they belong to Discord. They only live in
  the git-ignored cache. Without network the text falls back to Noto Sans and a
  warning says that line breaks may differ.
- Nothing in the bot may import `devtools`, and its dependencies stay in
  `requirements-dev.txt`.
