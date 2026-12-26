"""Manage ``welcome`` -> Moddy ``welcome_channel`` (one message)."""

from __future__ import annotations

import hashlib
import re

from utils.i18n import t

from ..base import Conversion, Converter, snowflake, text, usable_channel
from ._common import part

# Manage's defaults (events/guildMemberAdd.js).
DEFAULT_TITLE = "Bienvenue sur {server} !"
DEFAULT_DESCRIPTION = ("Hey {user} ! \n\nBienvenue sur **{server}** !\n"
                       "Tu es le **{memberCount}ème** membre !")
COLORS = {"gray": 0x36393F, "purple": 0x9B59B6, "red": 0xE74C3C}
MAX_MESSAGE = 1500
_HEX = re.compile(r"#?([0-9a-fA-F]{6})")


def _placeholders(value: str) -> str:
    return value.replace("{memberCount}", "{member_count}")


def convert(source, view, report) -> Conversion:
    data, paused = part(source)
    result = Conversion(report=report, paused=paused)
    channel = usable_channel(view, data.get("channelId"), report, "text", "news")
    if channel is None:
        return result

    title = _placeholders(text(data.get("title"), 256, DEFAULT_TITLE))
    description = _placeholders(text(data.get("description"), 4000, DEFAULT_DESCRIPTION))
    footer = "-# " + t("manage_migration.welcome.member_number", locale=view.locale)
    head = "{user}\n## " + title + "\n\n"
    description = description[:max(0, MAX_MESSAGE - len(head) - len(footer) - 1)]
    message = head + description + "\n" + footer

    custom = _HEX.fullmatch(str(data.get("backgroundCustomColor") or "").strip())
    if data.get("backgroundType") == "custom_color" and custom:
        color = int(custom.group(1), 16)
    else:
        color = COLORS.get(data.get("backgroundColor"), COLORS["gray"])
    # The closest look to Manage's banner: one plain colour (or the server's
    # picture), the avatar on the left, the text on the right.
    image = {"enabled": True, "style": "simple", "background_type": "color",
             "background_preset": "blurple", "background_color": color,
             "background_image": None,
             "text": t("modules.welcome_channel.image.badge", locale=view.locale)}

    entry_id = "wm_" + hashlib.sha256(f"manage:{view.guild_id}".encode()).hexdigest()[:8]
    result.config = {"version": 2, "messages": [{
        "id": entry_id, "channel_id": channel, "message": message, "accent_color": None,
        "enabled": True, "image": image, "created_by": None,
        "created_at": view.now.isoformat()}]}
    if data.get("backgroundType") == "image":
        encoded = data.get("backgroundImageBase64")
        url = data.get("backgroundImageUrl")
        if encoded or url:
            result.rows["backgrounds"] = [{"entry_id": entry_id, "base64": encoded, "url": url}]
        else:
            report.miss("welcome_background")
    report.count("messages")
    return result


CONVERTERS = (Converter("welcome", "welcome_channel", convert),)
