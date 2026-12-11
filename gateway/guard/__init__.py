"""Neutral guardrail layer (Shades P2-16, PLAN §8.9): specialised detectors of
prompt attacks, dangerous content and sensitive data behind one format.

``bot.gateway.guard.check(GuardRequest)`` → :class:`types.GuardVerdict`.
Which detectors run for which kind of text, in which order and with which
thresholds is :mod:`catalog` (set by the Moddy team only). Every detector is
an adapter of the gateway (quotas, rate limits, circuit breaker, logging).
Nothing here is imported at startup: the client is built on first use.
"""
