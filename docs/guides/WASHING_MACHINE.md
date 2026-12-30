# Washing machine

`devtools/wash` tortures a module: people of every rank press its buttons, fill
its forms with nonsense and type its commands, at random, while roles vanish and
the bot restarts. It is the **real bot**, on a fake Discord (`devtools/fakediscord`)
and a throwaway PostgreSQL. No token, no Internet.

**When to use it: a module or a command is new or substantially changed**, once its
tests pass. Zero fault, then done.

```bash
python -m devtools.wash tickets
```

About 30 seconds for 8 washes of 250 steps. `--list` gives the modules,
`make wash M=tickets` does the same.

## Install

PostgreSQL 14 or later on the machine (`initdb` is enough, nothing to configure). Or set
`WASH_DATABASE_URL`, a server where databases can be created: only databases made
by the wash are touched, but never point it at a real one.

## What it does

A *wash* is a new server and 250 steps drawn from a *seed*. A step is one of:

- someone opens `/config` and the module, presses a control, sends a form, runs a
  command, by slash or typed, writes in a channel;
- two people press the same button at the same time;
- Moddy loses a permission, a role or a channel disappears, a member leaves;
- Discord answers late or not at all, the database drops its connections;
- the bot restarts, time goes by.

It reports, once each, with the steps that led to it:

| Fault | Meaning |
|---|---|
| no answer | nothing within 3 seconds: the user sees "The application did not respond" |
| thinking forever | "Moddy is thinking…" never ends |
| dead button | nobody listens to it (usually after a restart, rule 8) |
| silent click | the click is accepted and nothing happens |
| refused by Discord | the payload breaks a limit of the API |
| text | `{placeholder}`, `None`, a raw i18n key |
| too many messages | one gesture floods a channel |
| error in the log | an `ERROR`, with its traceback |
| rights | someone without the right changed a setting, or an action ran for them |
| leak | something changed on the neighbour server |
| settings | `/config` no longer opens the module at the end |

What the machine broke itself (an outage, a permission taken away) is not a fault
if the bot copes with it.

## Finding and fixing

Each fault gives the command that plays it again, up to the step where it happens:

```bash
python -m devtools.wash tickets --seed 3 --steps 157 -v
```

The same seed gives almost always the same wash, not always: the threads and
PostgreSQL are real. If it does not come back, run a few more washes
(`--first 100 --washes 16`).

Fix the bot, add a test (`tests/test_washing_machine_finds.py` or the module's own),
wash again **with other seeds**. Never make the machine kinder to get a module
through; a real mistake of the machine is fixed in the machine, saying so.

## Helping it reach a module

`devtools/wash/setups.py`: the module's commands, and a configuration to start from
when a random one would never get there (tickets needs a panel and its roles).

## What it does not see

- It is a fake Discord: limits, permissions and payload rules were written from the
  documentation. A route it does not know fails loudly (add it in `server.py`).
- OpenAI, DeepL, Redis, the backend and the feeds are absent: only the way the bot
  copes without them is tested.
- It knows that a click does *something*, not that it does the *right* thing: that is
  what the tests are for.
- One wash can miss a fault, hence eight of them.
- `datetime.now()` stays real while the clock of the bot jumps: what waits for a date
  in the database does not come due.
