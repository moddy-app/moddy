"""Sends Moddy's health and activity to Datadog (docs/infra/DATADOG.md).

Off unless ``DD_API_KEY`` is set. ``MODDY_DATADOG_METRICS=0`` turns it off.
"""

import logging
import math
import os
from datetime import datetime, timezone

import psutil
from discord.ext import commands, tasks

from utils.datadog_metrics import DatadogSender, ErrorCounter, MetricsBuffer, tag_value

logger = logging.getLogger("moddy.datadog")

INTERVAL_S = 30


class DatadogMetrics(commands.Cog):
    def __init__(self, bot, sender: DatadogSender):
        self.bot = bot
        self.sender = sender
        self.buffer = MetricsBuffer()
        self.common = [
            f"env:{tag_value(os.environ.get('DD_ENV', 'production'))}",
            f"service:{tag_value(os.environ.get('DD_SERVICE', 'moddy'))}",
        ]
        self.process = psutil.Process()
        self.process.cpu_percent()  # the first call only sets the reference point
        self.error_counter = ErrorCounter(self.buffer)

    async def cog_load(self):
        logging.getLogger().addHandler(self.error_counter)
        self.flush.start()

    async def cog_unload(self):
        self.flush.cancel()
        logging.getLogger().removeHandler(self.error_counter)

    # -- events ---------------------------------------------------------------

    @commands.Cog.listener()
    async def on_socket_event_type(self, event_type: str):
        self.buffer.count("gateway.events")

    @commands.Cog.listener()
    async def on_app_command_completion(self, interaction, command):
        self._count_command(command, "ok")

    @commands.Cog.listener()
    async def on_moddy_app_command_error(self, interaction, error):
        self._count_command(interaction.command, "error")

    def _count_command(self, command, status: str) -> None:
        # The root name only (/levels add -> levels): fewer time series.
        root = getattr(command, "root_parent", None) or command
        self.buffer.count("commands", command=getattr(root, "name", None), status=status)

    @commands.Cog.listener()
    async def on_guild_join(self, guild):
        self.buffer.count("guilds.joined")

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        self.buffer.count("guilds.left")

    # -- periodic -------------------------------------------------------------

    def collect(self) -> None:
        """Read the current state into gauges."""
        bot, gauge = self.bot, self.buffer.gauge
        ready = bot.is_ready()
        gauge("up", int(ready))
        latencies = getattr(bot, "latencies", None) or [(0, bot.latency)]
        for shard_id, latency in latencies:
            if math.isfinite(latency):
                gauge("latency_ms", round(latency * 1000), shard=shard_id)
        if ready:
            gauge("guilds", len(bot.guilds))
            gauge("members", sum(g.member_count or 0 for g in bot.guilds))
        gauge("uptime_s", int((datetime.now(timezone.utc) - bot.launch_time).total_seconds()))
        gauge("memory_mb", round(self.process.memory_info().rss / 1_048_576, 1))
        gauge("cpu_percent", self.process.cpu_percent())
        gauge("database.up", int(bot.db is not None))
        gauge("redis.up", int(bot.redis is not None))

    @tasks.loop(seconds=INTERVAL_S)
    async def flush(self):
        try:
            self.collect()
            await self.sender.send(self.buffer.drain(interval=INTERVAL_S, common=self.common))
        except Exception:  # an exception would stop the loop for good
            logger.warning("Bot metrics flush failed", exc_info=True)


async def setup(bot):
    api_key = os.environ.get("DD_API_KEY", "").strip()
    if not api_key or os.environ.get("MODDY_DATADOG_METRICS", "1") == "0":
        logger.info("Datadog bot metrics off (no DD_API_KEY, or MODDY_DATADOG_METRICS=0)")
        return
    site = os.environ.get("DD_SITE", "").strip() or "us5.datadoghq.com"
    await bot.add_cog(DatadogMetrics(bot, DatadogSender(api_key, site)))
