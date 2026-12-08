from __future__ import annotations
import asyncio
import json
import logging
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Optional

from .spec import CallSpec
from .config import GatewayConfig

logger = logging.getLogger("moddy.gateway.logger")

# Without Redis the buffer lives in memory instead: bounded, so a PG outage
# drops the oldest log rows rather than growing without limit.
_LOCAL_BUFFER_MAX = 10_000


def _estimate_cost(
    config: GatewayConfig,
    provider: str,
    model: Optional[str],
    tokens_prompt: int,
    tokens_completion: int,
    pricing: Optional[dict] = None,
    tokens_cached: int = 0,
) -> Optional[float]:
    if not model:
        return None
    if pricing:
        # Neutral LLM layer: the catalogue's prices travel on the call
        # (integer micro-dollars per million tokens), cached tokens included.
        try:
            cached = max(0, min(tokens_cached, tokens_prompt))
            micros_x_mtok = (
                (tokens_prompt - cached) * int(pricing.get("in", 0))
                + cached * int(pricing.get("cached_in", 0))
                + tokens_completion * int(pricing.get("out", 0))
            )
            micros = -(-micros_x_mtok // 1_000_000)
            return round(micros / 1_000_000, 8) if micros > 0 else None
        except (TypeError, ValueError):
            return None
    total = 0.0
    in_key = (provider, model, "input")
    out_key = (provider, model, "output")
    if in_key in config.cost_table:
        total += config.cost_table[in_key] * tokens_prompt / 1_000_000
    if out_key in config.cost_table:
        total += config.cost_table[out_key] * tokens_completion / 1_000_000
    return round(total, 8) if total > 0 else None


class GatewayLogger:
    """Two-tier logging:
    1. Real-time webhook via bot.tech_logger (best-effort, fire-and-forget).
    2. Buffered PG writes via Redis list flushed by a background task.
    """

    def __init__(self, redis, pool, config: GatewayConfig, tech_logger=None,
                 stats=None):
        self._redis = redis
        self._pool = pool
        self._config = config
        self._tech_logger = tech_logger
        # bot.stats, when the gateway runs inside the bot. api_calls stays the
        # fine-grained truth; these counters are the same facts pre-aggregated
        # per guild and per day, so "what did this server cost us in August"
        # is a three-row read instead of a scan (see docs/infra/STATS.md).
        self._stats = stats
        self._flush_task: Optional[asyncio.Task] = None
        self._webhook_tasks: set = set()
        self._local: deque = deque(maxlen=_LOCAL_BUFFER_MAX)

    def set_tech_logger(self, tech_logger) -> None:
        self._tech_logger = tech_logger

    def set_stats(self, stats) -> None:
        self._stats = stats

    def start(self) -> None:
        self._flush_task = asyncio.create_task(
            self._flush_loop(), name="gateway-log-flush"
        )

    async def stop(self) -> None:
        if self._flush_task:
            self._flush_task.cancel()
            try:
                await self._flush_task
            except asyncio.CancelledError:
                pass
        try:
            await self._do_flush()
        except Exception as exc:
            logger.warning("Final gateway log flush failed: %s", exc)

    async def record(
        self,
        spec: CallSpec,
        *,
        success: bool,
        latency_ms: int,
        attempts: int,
        tokens_prompt: int = 0,
        tokens_completion: int = 0,
        tokens_total: int = 0,
        error_type: Optional[str] = None,
        request_payload: Optional[dict] = None,
        response_data: Any = None,
        tokens_cached: int = 0,
    ) -> None:
        """Buffer a log entry and fire the staff webhook.

        ``request_payload`` (the prompt sent) and ``response_data`` (the raw
        response) are forwarded to the webhook only — they are attached there as
        text files and are intentionally NOT persisted in the Redis buffer / PG
        table to keep those lean.
        """
        cost = _estimate_cost(
            self._config, spec.provider, spec.model, tokens_prompt, tokens_completion,
            pricing=spec.metadata.get("pricing"), tokens_cached=tokens_cached,
        )
        entry = {
            "correlation_id": spec.correlation_id,
            "call_type": spec.call_type,
            "provider": spec.provider,
            "operation": spec.operation,
            "model": spec.model,
            "guild_id": spec.metadata.get("guild_id"),
            "user_id": spec.metadata.get("user_id"),
            "quota_targets": [
                {"scope": t.scope.value, "key": t.key, "type": t.type}
                for t in spec.quota
            ],
            "tokens_prompt": tokens_prompt,
            "tokens_completion": tokens_completion,
            "tokens_total": tokens_total,
            "latency_ms": latency_ms,
            "attempts": attempts,
            "success": success,
            "error_type": error_type,
            "estimated_cost": cost,
            "ts": datetime.now(timezone.utc).isoformat(),
        }
        # Neutral LLM layer: role, usage tier, catalogue version and cached
        # tokens (webhook + Redis buffer; the api_calls row keeps role via
        # call_type "llm_<role>"). Never message content.
        if spec.metadata.get("llm_role"):
            entry["llm_role"] = spec.metadata.get("llm_role")
            entry["llm_tier"] = spec.metadata.get("tier")
            entry["llm_feature"] = spec.metadata.get("feature")
            entry["catalog_version"] = spec.metadata.get("catalog_version")
            entry["tokens_cached"] = tokens_cached

        self._count(entry)

        # Push to the buffer (Redis, or memory when Redis is not configured)
        if self._redis is None:
            self._local.append(entry)
        else:
            try:
                await self._redis.rpush(self._config.log_buffer_key, json.dumps(entry))
            except Exception as exc:
                # Redis down: keep the entry in memory (bounded deque) so the
                # next PG flush still writes it.
                logger.debug("Redis buffer push failed: %s", exc)
                self._local.append(entry)

        # Real-time webhook (best-effort, fire-and-forget)
        if self._tech_logger:
            task = asyncio.create_task(
                self._safe_webhook(entry, request_payload, response_data),
                name="gateway-webhook-log",
            )
            self._webhook_tasks.add(task)  # strong ref: asyncio holds tasks weakly
            task.add_done_callback(self._webhook_tasks.discard)

    def _count(self, entry: dict) -> None:
        """Fold one call into the daily counters. Synchronous and unfailing."""
        if self._stats is None:
            return
        try:
            dims = {
                "provider": entry["provider"],
                "model": entry.get("model") or "none",
                "call_type": entry["call_type"],
            }
            guild_id = entry.get("guild_id")
            self._stats.incr("ai.calls", guild_id=guild_id,
                             dims={**dims, "ok": entry["success"]})
            tokens = entry.get("tokens_total") or 0
            if tokens:
                self._stats.incr("ai.tokens", guild_id=guild_id,
                                 value=tokens, dims=dims)
            cost = entry.get("estimated_cost")
            if cost:
                # Stored in millionths of a dollar: the counter column is a
                # BIGINT, and a float would not survive the additive upsert.
                self._stats.incr("ai.cost", guild_id=guild_id,
                                 value=int(round(float(cost) * 1_000_000)),
                                 dims=dims)
        except Exception as exc:
            logger.debug("Gateway stats counting failed: %s", exc)

    async def _safe_webhook(
        self,
        entry: dict,
        request_payload: Optional[dict] = None,
        response_data: Any = None,
    ) -> None:
        try:
            await self._tech_logger.log_api_call(
                entry,
                request_payload=request_payload,
                response_data=response_data,
            )
        except Exception as exc:
            logger.debug("Webhook log failed: %s", exc)

    # -------------------------------------------------------------- PG flush

    async def _flush_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(self._config.log_flush_interval)
                await self._do_flush()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("Log flush loop error: %s", exc)

    async def _do_flush(self) -> None:
        if not self._pool:
            return

        batch_size = self._config.log_flush_batch
        rows = []
        if self._redis is not None:
            rows = await self._pop_redis(batch_size)
            if rows is None:
                rows = []
        # Entries kept in memory while Redis was unavailable (or not configured).
        while self._local and len(rows) < batch_size:
            rows.append(self._local.popleft())

        if not rows:
            return

        try:
            await self._insert_rows(rows)
            logger.debug("Flushed %d gateway log entries to PG", len(rows))
        except Exception as exc:
            logger.warning("PG flush failed (%d rows): %s", len(rows), exc)
            await self._requeue(rows)

    async def _pop_redis(self, batch_size: int) -> Optional[list]:
        try:
            pipe = self._redis.pipeline()
            for _ in range(batch_size):
                pipe.lpop(self._config.log_buffer_key)
            results = await pipe.execute()
            rows = []
            for raw in results:
                if not raw:
                    continue
                try:
                    rows.append(json.loads(raw))
                except (TypeError, ValueError):
                    logger.warning("Dropping an unreadable gateway log entry")
            return rows
        except Exception as exc:
            logger.warning("Failed to pop log buffer from Redis: %s", exc)
            return None

    async def _insert_rows(self, rows: list) -> None:
        async with self._pool.acquire() as conn:
            await conn.executemany(
                """
                INSERT INTO api_calls (
                    correlation_id, call_type, provider, operation, model,
                    guild_id, user_id, quota_targets,
                    tokens_prompt, tokens_completion, tokens_total,
                    latency_ms, attempts, success, error_type,
                    estimated_cost, created_at
                ) VALUES (
                    $1, $2, $3, $4, $5,
                    $6, $7, $8::jsonb,
                    $9, $10, $11,
                    $12, $13, $14, $15,
                    $16, $17
                )
                """,
                [
                    (
                        row["correlation_id"],
                        row["call_type"],
                        row["provider"],
                        row["operation"],
                        row.get("model"),
                        row.get("guild_id"),
                        row.get("user_id"),
                        json.dumps(row.get("quota_targets", [])),
                        row.get("tokens_prompt", 0),
                        row.get("tokens_completion", 0),
                        row.get("tokens_total", 0),
                        row.get("latency_ms", 0),
                        row.get("attempts", 1),
                        row["success"],
                        row.get("error_type"),
                        row.get("estimated_cost"),
                        datetime.fromisoformat(row["ts"]),
                    )
                    for row in rows
                ],
            )

    async def _requeue(self, rows: list) -> None:
        """Put rows back at the front of the buffer after a failed PG write."""
        if self._redis is None:
            self._local.extendleft(reversed(rows))
            return
        try:
            pipe = self._redis.pipeline()
            for row in reversed(rows):
                pipe.lpush(self._config.log_buffer_key, json.dumps(row))
            await pipe.execute()
        except Exception as exc2:
            logger.error("Failed to re-queue log entries to Redis, keeping them in memory: %s", exc2)
            self._local.extendleft(reversed(rows))
