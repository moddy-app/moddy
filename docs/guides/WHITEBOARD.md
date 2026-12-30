# Whiteboard

`devtools/board` puts every screen of a module on one page, in columns, with an
arrow from each button to the screen it opens. The screens come from the **real
bot**, on the fake Discord of the [washing machine](WASHING_MACHINE.md), and are
drawn by the [message preview](MESSAGE_PREVIEW.md).

**When to use it**: to show the screens of a new module before coding them, to look
at a whole module at once, to compare before and after a change.

```bash
python -m devtools.board tickets
```

The page is `previews/boards/tickets/index.html` (git-ignored, one file, opens
anywhere). About 15 seconds. `--list` gives the boards.

On the page: French or English, light or dark, zoom (buttons, or Ctrl + wheel), drag
to move. A control circled in blue opens another screen: click it to go there (a list
shows its screens one after the other).

The five languages are walked through and checked against Discord's limits. A problem
is written above the screen and in the terminal. `--check` only does that.

## Before and after

Each different version is kept beside the page (`screens-001.json`…). A screen that
changed since the previous one has a "See before" button, a new one says so. To
compare with another version: `--before previews/boards/tickets/screens-002.json`.

## Writing a board

One file, `devtools/board/boards/<module>.py`, with the path to walk through:

```python
async def board(b: Walk) -> None:
    b.group("Settings")                      # a column
    await b.settings("Tickets settings")     # /config, then the module
    await b.press("New panel", "moddy:tickets:cfg:add", on="Tickets settings")

    b.group("Members")
    b.posted("Panel", w.WELCOME)             # last message of a channel, or of a DM
    await b.press("Opened", "moddy:tickets:open:.*", on="Panel", who=w.LUCAS)
```

| Call | Screen |
|---|---|
| `settings(title)` | the module in `/config` |
| `command(title, "ticket close", reason="…")` | the answer to a slash command |
| `press(title, custom_id, on=…, values=…, who=…)` | what a control opens; the id can be a pattern |
| `submit(title, [answers], on=…)` | what a form answers |
| `posted(title, channel, control=…, has=…, after=…)` | a message the bot posted; `after` draws the arrow |
| `draw(title, view, variant=…, links=…)` | an idea, not coded yet |

A path that no longer exists stops with the controls that are there: a renamed button
must be renamed on the board too. The starting configuration is the one of
`devtools/wash/setups.py`.

## Proposing a screen

`draw` takes a view, a modal, or plain JSON. It is circled with a dashed line and
says it is not coded yet. Two proposals for the same screen: same title, different
`variant`. `links` is `{custom_id: [titles]}`.

Once accepted, the screen is coded and its `draw` becomes a `press`.
