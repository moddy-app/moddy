"""
Moddy AI Automod — message processing pipeline.

Strict scope: take a message, run it through the funnel, and — when needed —
produce a moderation :class:`Decision`. This package **decides**; it never
applies sanctions, never writes to a database, never executes anything. The
caller (``modules/automod_ai.py``) consumes the :class:`Decision` and acts on it.

Funnel order (see ``docs/features/AUTOMOD.md``):

    1. pre-filter        (bot / system / empty -> STOP)
    2. trivial allowlist ("ok", "mdr", "gg"…    -> STOP)
    3. regex blocklist   (match -> nano, source=regex)
    4. embedding         (score >= threshold -> nano, source=embedding;
                          else STOP)
    5. nano              (the ONLY decider)

Everything external (embeddings + nano chat) goes through ``bot.gateway`` so
quotas, resilience and logging are enforced centrally. No provider SDK is ever
imported here.

The package is intentionally **scalable**: the funnel above is the
``content`` detector (insults / problematic messages). Future detectors
(anti-link, anti-invite, anti-spam, anti-raid) plug in as additional automod
*features* in ``modules/automod_ai.py`` without touching this package.
"""

# Exports are resolved on first access (PEP 562): importing a light submodule
# (``automod.normalize``) no longer loads the whole engine (RAM, P2-12).
_EXPORTS = {
    "Signal": "schemas",
    "Decision": "schemas",
    "TargetMessage": "schemas",
    "ContextMessage": "schemas",
    "AuthorHistory": "schemas",
    "BlocklistEntry": "schemas",
    "AutomodEngine": "engine",
    "get_engine": "engine",
}


def __getattr__(name):
    import importlib

    module = _EXPORTS.get(name)
    if module is None:
        if name.startswith("_"):
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        try:   # a submodule (``automod.constants``, ``automod.engine``…)
            return importlib.import_module(f".{name}", __name__)
        except ModuleNotFoundError as exc:
            if exc.name != f"{__name__}.{name}":
                raise
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from None
    value = getattr(importlib.import_module(f".{module}", __name__), name)
    globals()[name] = value
    return value


__all__ = [
    "Signal",
    "Decision",
    "TargetMessage",
    "ContextMessage",
    "AuthorHistory",
    "BlocklistEntry",
    "AutomodEngine",
    "get_engine",
    "constants",
]
