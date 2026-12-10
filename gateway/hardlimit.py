"""Hard daily spend limit on paid LLM calls (``LLM_HARD_LIMIT_USD_PER_DAY``).

The usage tiers (``gateway/llm/tiers.py``) *degrade* quality; this module
*refuses*. It sits in ``GatewayExecutor`` — the single path every provider
call takes — and every ``llm_complete`` call goes through it, whatever the
caller. The Bedrock adapter additionally refuses any call that does not carry
the reservation id set here.

How it cannot be overshot:

1. **Worst-case reservation before the call.** The cost of one attempt is
   bounded from what the call *can* cost, not what it usually costs:

   - input tokens <= UTF-8 bytes of the serialized request (+ margin): a
     token always covers at least one byte, and JSON escaping only adds bytes;
   - output tokens <= ``max_output_tokens`` (the provider enforces it);
   - input priced at ``max(input, cached input) * 2`` (cache writes cost up to
     2x on Bedrock), output at the output price.

   Every attempt the executor may make (``max_retries + 1``) is reserved.
2. **Atomic check in Redis (Lua):** ``spent + reserved + this <= limit`` or the
   call is refused before any network call. Concurrent calls and several
   processes share the same counters, so together they cannot pass the limit.
3. **Settlement after the call:** the reservation is released and the cost is
   added — the real cost of a served attempt (cache writes at 2x on Bedrock),
   and the **full worst case** of every attempt that may have been billed
   without us seeing the bill (timeout, cut connection, 5xx). Only a 4xx /
   429, where the provider served nothing, costs zero.
4. **Fail closed:** no Redis, Redis error, a limit of 0, an invalid value, a
   price of 0 on a paid call: refused. A settlement that cannot be written
   leaves the reservation counted until the day ends (never released early).

The day is UTC; the keys carry the date and expire after 48 h.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Optional

from .errors import GatewayError

logger = logging.getLogger("moddy.gateway.hardlimit")

#: Operations covered (paid per token). ``llm_moderate`` is OpenAI's free
#: moderation endpoint and Bedrock refuses it.
LIMITED_OPERATIONS = frozenset({"llm_complete"})

#: Tokens added to the byte count for what the provider wraps around the
#: request (role markers, tool formatting, Bedrock's JSON instruction).
INPUT_MARGIN_TOKENS = 2_000
#: Cache writes cost up to 2x the input price (Bedrock, 1-hour cache).
INPUT_PRICE_FACTOR = 2
#: Providers that bill prompt-cache writes above the input price.
CACHE_WRITE_SURCHARGE_PROVIDERS = frozenset({"bedrock"})

KEY_TTL_SECONDS = 172_800
METADATA_KEY = "hard_limit_reservation"

ENV_NAME = "LLM_HARD_LIMIT_USD_PER_DAY"
DEFAULT_USD = "20"


class HardLimitError(GatewayError):
    """The call was refused by the hard spend limit (or it cannot be checked)."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(f"LLM hard spend limit: {reason}")


def parse_limit_usd(raw: Optional[str]) -> int:
    """Env value (USD, decimal) -> micro-dollars. Invalid or negative -> 0 (block all)."""
    value = DEFAULT_USD if raw is None or not str(raw).strip() else str(raw).strip()
    try:
        dec = Decimal(value)
    except InvalidOperation:
        logger.error("%s=%r is not a number: every paid LLM call is refused", ENV_NAME, raw)
        return 0
    if not dec.is_finite() or dec <= 0:
        logger.error("%s=%r: every paid LLM call is refused", ENV_NAME, raw)
        return 0
    return int(dec * 1_000_000)


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d")


def spent_key(day: str) -> str:
    return f"llm:hardlimit:spent:{day}"


def reserved_key(day: str) -> str:
    return f"llm:hardlimit:reserved:{day}"


def _cost(tokens: int, price_micros_per_mtok: int) -> int:
    """Integer micro-dollars, rounded up."""
    return -(-max(0, tokens) * max(0, price_micros_per_mtok) // 1_000_000)


def attempt_bound(spec) -> int:
    """Worst-case cost of ONE attempt of ``spec``, in micro-dollars.

    Raises HardLimitError when it cannot be bounded (no or zero prices,
    no output cap).
    """
    pricing = (spec.metadata or {}).get("pricing") or {}
    price_in = int(pricing.get("in") or 0)
    price_cached = int(pricing.get("cached_in") or 0)
    price_out = int(pricing.get("out") or 0)
    if price_in <= 0 or price_out <= 0:
        raise HardLimitError(
            f"no price for {spec.provider}:{spec.model} in the catalogue — cannot bound the cost")
    max_out = (spec.payload or {}).get("max_output_tokens")
    if not isinstance(max_out, int) or isinstance(max_out, bool) or max_out <= 0:
        raise HardLimitError("no max_output_tokens — cannot bound the cost")
    request = (spec.payload or {}).get("request")
    raw = json.dumps(request, ensure_ascii=True, separators=(",", ":"))
    input_tokens = len(raw.encode("utf-8")) + INPUT_MARGIN_TOKENS
    schema = request.get("json_schema") if isinstance(request, dict) else None
    if schema:
        input_tokens += len(json.dumps(schema, ensure_ascii=True).encode("utf-8"))
    in_price = max(price_in, price_cached) * INPUT_PRICE_FACTOR
    return _cost(input_tokens, in_price) + _cost(max_out, price_out)


def served_cost(spec, usage: Optional[tuple[int, int, int]]) -> int:
    """Cost of an attempt that was served: (prompt, completion, cached) tokens.

    Never below what the budget tracker charges; on providers that bill cache
    writes above the input price, every uncached input token at 2x.
    """
    pricing = (spec.metadata or {}).get("pricing") or {}
    price_in = int(pricing.get("in") or 0)
    price_cached = int(pricing.get("cached_in") or 0)
    price_out = int(pricing.get("out") or 0)
    prompt, completion, cached = usage or (0, 0, 0)
    cached = max(0, min(cached, prompt))
    uncached = max(0, prompt - cached)
    factor = INPUT_PRICE_FACTOR if spec.provider in CACHE_WRITE_SURCHARGE_PROVIDERS else 1
    return (_cost(uncached, price_in * factor) + _cost(cached, price_cached)
            + _cost(completion, price_out))


# Atomic in Redis: check and reserve in one step.
RESERVE_LUA = """
local spent = tonumber(redis.call('GET', KEYS[1]) or '0')
local reserved = tonumber(redis.call('GET', KEYS[2]) or '0')
local amount = tonumber(ARGV[1])
local limit = tonumber(ARGV[2])
if amount <= 0 or limit <= 0 or spent + reserved + amount > limit then
  return 0
end
redis.call('INCRBY', KEYS[2], amount)
redis.call('EXPIRE', KEYS[2], tonumber(ARGV[3]))
return 1
"""

SETTLE_LUA = """
local left = redis.call('DECRBY', KEYS[2], tonumber(ARGV[1]))
if left < 0 then redis.call('SET', KEYS[2], 0) end
redis.call('INCRBY', KEYS[1], tonumber(ARGV[2]))
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[3]))
redis.call('EXPIRE', KEYS[2], tonumber(ARGV[3]))
return 1
"""


@dataclass
class HardReservation:
    id: str
    day: str
    amount: int
    per_attempt: int


class HardSpendLimit:
    """Daily hard limit shared by every process through Redis."""

    def __init__(self, redis, limit_micros: int, *, today: Callable[[], str] = _today):
        self._redis = redis
        self.limit_micros = max(0, int(limit_micros))
        self._today = today

    def set_redis(self, redis) -> None:
        self._redis = redis

    async def reserve(self, spec, attempts: int) -> HardReservation:
        """Reserve the worst case of ``attempts`` attempts, or raise HardLimitError."""
        if self.limit_micros <= 0:
            raise HardLimitError(f"{ENV_NAME} is 0 or invalid")
        per_attempt = attempt_bound(spec)
        amount = per_attempt * max(1, attempts)
        if self._redis is None:
            raise HardLimitError("Redis unavailable — spend cannot be checked")
        day = self._today()
        try:
            ok = await self._redis.eval(RESERVE_LUA, 2, spent_key(day), reserved_key(day),
                                        amount, self.limit_micros, KEY_TTL_SECONDS)
        except Exception as exc:
            raise HardLimitError(f"Redis error — spend cannot be checked ({exc})") from exc
        if not ok:
            logger.error(
                "LLM hard limit reached: %s:%s refused (worst case %d µ$, limit %d µ$/day)",
                spec.provider, spec.model, amount, self.limit_micros)
            raise HardLimitError("daily limit reached")
        return HardReservation(str(uuid.uuid4()), day, amount, per_attempt)

    async def settle(self, reservation: HardReservation, cost_micros: int) -> None:
        cost = max(0, int(cost_micros))
        if cost > reservation.amount:
            logger.critical("LLM hard limit: a call cost %d µ$, above its reservation of %d µ$",
                            cost, reservation.amount)
        if self._redis is None:
            logger.error("LLM hard limit: settlement lost (no Redis); reservation stays counted")
            return
        try:
            await self._redis.eval(SETTLE_LUA, 2, spent_key(reservation.day),
                                   reserved_key(reservation.day), reservation.amount, cost,
                                   KEY_TTL_SECONDS)
        except Exception as exc:
            logger.error("LLM hard limit: settlement failed (%s); reservation stays counted", exc)

    async def snapshot(self) -> dict[str, Any]:
        """Spent / reserved / limit today (for staff tools). Never raises."""
        out: dict[str, Any] = {"limit": self.limit_micros, "spent": None, "reserved": None}
        if self._redis is None:
            return out
        day = self._today()
        try:
            spent, reserved = await self._redis.mget([spent_key(day), reserved_key(day)])
            out["spent"] = int(spent or 0)
            out["reserved"] = int(reserved or 0)
        except Exception:
            pass
        return out


class AttemptLedger:
    """Counts what each attempt may have cost (filled by the executor's wrapper)."""

    def __init__(self, per_attempt: int):
        self.per_attempt = per_attempt
        self.unseen_billable = 0   # attempts that may have been billed, bill unseen

    def failed(self, exc: BaseException) -> None:
        from .errors import ProviderError, RateLimitError
        if isinstance(exc, RateLimitError):
            return
        if isinstance(exc, ProviderError) and 400 <= exc.status < 500:
            return
        # Timeout (cancellation), cut connection, 5xx, anything unknown.
        self.unseen_billable += 1

    def total(self, spec, served_usage: Optional[tuple[int, int, int]]) -> int:
        cost = self.unseen_billable * self.per_attempt
        if served_usage is not None:
            prompt = served_usage[0]
            if not isinstance(prompt, int) or prompt <= 0:
                # A served call always reads some input: no usage (or a broken
                # adapter) is not trusted, the attempt costs its worst case.
                logger.error("LLM hard limit: %s:%s reported no usage — charged at the worst case",
                             spec.provider, spec.model)
                cost += self.per_attempt
            else:
                cost += served_cost(spec, served_usage)
        return cost
