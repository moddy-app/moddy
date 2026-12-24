# Loading checklist

The live list of steps shown while a long task runs (several seconds or more), with the same
shapes as Brocoli in brighter colours. First used by `/backup`, then by the mass actions
([MASS_ACTIONS.md](../features/MASS_ACTIONS.md)). For a short wait, one `active` line is enough.

```
### Applying "My backup"
(green check)  Roles · 3
(spinner)      Channels · 3/6
(circle)       Server settings
-# You can close this message, the result will come by DM.
[Stop]
```

## What to reuse

| File | Role |
|---|---|
| `utils/step_icons.py` | the only shared code: `await load(bot)`, `step_line(state, label)` |
| `utils/app_emojis.py` | uploads the icons to the app by itself, `.png` and `.gif` |
| `assets/emojis/steps/` | `step_done.png`, `step_loading.gif`, `step_failed.png`, `step_todo.png` |

Colours: blue `#1E80FF`, green `#12A84A`, red `#F0303C`, grey for `todo`. To redraw one, give it
a **new name**: Moddy never replaces an emoji it already uploaded.

States: `done`, `active`, `failed`, `todo`. No emoji ID to write and no `_dark` twin: the colours
read on both themes. Until the upload is done, `step_line` uses Moddy's usual icons.

## Look

- While it runs: **no accent colour**, a title without icon, all the steps, one `-#` line at the end.
- `active` shows the progress (`Channels · 3/6`), `done` the total (`Roles · 3`).
- What failed goes in `-#` right under its step, two lines at most, then "and N more".
- When it is over: same message, same list, with an accent (`success`, `warning`, `error`) and a
  title that says the result.
- Buttons sit in an `ActionRow` **under** the container.
- Every text goes through i18n, in the 5 languages.

## Minimal example

```python
import asyncio
import logging
import time
from dataclasses import dataclass

import discord
from discord import ui

from cogs.error_handler import BaseView
from config import COLORS
from utils import step_icons

logger = logging.getLogger("moddy.my_module")


@dataclass
class Step:
    label: str                 # already translated
    total: int = 0
    state: str = "todo"        # todo | active | done | failed
    count: int = 0


def build(title: str, steps: list[Step], hint: str = "", color: str | None = None,
          *buttons: ui.Item) -> ui.LayoutView:
    lines = []
    for step in steps:
        label = step.label
        if step.total and step.state == "done":
            label += f" · {step.total}"
        elif step.total and (step.state != "todo" or step.count):
            label += f" · {step.count}/{step.total}"
        lines.append(step_icons.step_line(step.state, label))
    box = ui.Container(accent_colour=discord.Colour(COLORS[color]) if color else None)
    for text in (f"### {title}", "\n".join(lines), f"-# {hint}" if hint else ""):
        if text:
            box.add_item(ui.TextDisplay(text))
    view = BaseView()
    view.add_item(box)
    if buttons:
        view.add_item(ui.ActionRow(*buttons))
    return view


class Task:
    EVERY = 4.0                # seconds between two edits (Discord rate limit)

    def __init__(self, steps, work, show):
        self.steps, self.work, self.show = steps, work, show
        self.stop = asyncio.Event()
        self.status, self._shown = "running", 0.0

    async def refresh(self, force: bool = False) -> None:
        if not force and time.monotonic() - self._shown < self.EVERY:
            return
        self._shown = time.monotonic()
        try:
            await self.show(self)
        except discord.HTTPException as exc:      # message closed, token expired
            logger.debug("Progress not shown: %s", exc)

    async def run(self) -> None:
        for step in self.steps:
            step.state = "active"
            await self.refresh(force=True)
            for index in range(step.total):
                if self.stop.is_set():            # only between two actions
                    step.state, self.status = "todo", "stopped"
                    return await self.refresh(force=True)
                try:
                    await self.work(step, index)
                except Exception:                 # one failure costs one action
                    logger.exception("%s failed", step.label)
                    step.state = "failed"
                else:
                    step.count += 1
                await self.refresh()
            if step.state == "active":
                step.state = "done"
        self.status = "partial" if any(s.state == "failed" for s in self.steps) else "done"
        await self.refresh(force=True)
```

Starting it from an interaction already deferred:

```python
await step_icons.load(interaction.client)

async def show(task):
    await interaction.edit_original_response(view=build("…", task.steps))  # colour from task.status

interaction.client.spawn(Task(steps, work, show).run(), name="my-task")
```

## Traps

- **An interaction token lasts 15 minutes.** After that the message can no longer be edited: the task
  must go on, and the result goes through `bot.notifications` (never `user.send`).
- **`bot.spawn()`**, never a bare `asyncio.create_task`.
- **At most one edit every 4 s**, except when the step changes.
- **A restart kills the task.** If it matters, keep a row in the database with a heartbeat and report
  the cut runs (`guild_backup_jobs`, `BackupService.sweep`).
- **An `asyncio.wait_for` or a stop must not cut a write in the middle**: check the stop between two actions.

## Stop button

Example: `StopButton` in `utils/backup_views.py`, `BackupService.stop` and `Restorer`.

1. Keep the running tasks in memory by id (`running[job_id]`), and remove them in a `finally`.
2. The button is a `DynamicItem` with the task id in its `custom_id` (`moddy:<module>:stop:<id>`), so an
   old message never stops another task. Register it for persistence (PERSISTENT_VIEWS.md).
3. The click goes through an action (ACTIONS.md) that checks who may stop, then sets the event.
4. Show the button disabled ("Stopping…") at once, and use the click's interaction for the next edits:
   its token is newer.
5. At the end: status `stopped`, unfinished steps in `todo`, and say that what was done stays.
6. Unknown id (already over, or a restart): say so, no error.

## Before you finish

Draw the states *running*, *stopping*, *stopped*, *done* and *failed* with `python -m devtools.preview`
(MESSAGE_PREVIEW.md), dark and light, and look at them.
