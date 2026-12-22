"""What a render depends on besides the message itself."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, Optional, Tuple

from .assets import Assets

#: Fixed clock, so the same message always gives the same picture.
NOW = datetime(2026, 1, 15, 14, 30, tzinfo=timezone.utc)

#: Texts the Discord client writes itself.
CLIENT_TEXT = {
    "en": {
        "select": "Make a selection", "clock": "2:30 PM", "used": "used",
        "ephemeral": "Only you can see this", "dismiss": "Dismiss message",
        "color": "Choose a color", "clear": "Clear selection", "cancel": "Cancel", "submit": "Submit",
        "form": "This form will be submitted to {app}. Do not share passwords or other sensitive information.",
        "drop_one": "Drop file here or {browse}", "drop_many": "Drop files here or {browse}",
        "browse": "browse", "upto": "Upload up to {count} files", "single": "Upload 1 file",
        "spoiler": "Spoiler",
        "user": "user", "role": "role", "channel": "channel",
    },
    "fr": {
        "select": "Fais un choix", "clock": "14:30", "used": "a utilisé",
        "ephemeral": "Toi seul(e) peux voir ceci", "dismiss": "Rejeter le message",
        "color": "Choisis une couleur", "clear": "Effacer la sélection", "cancel": "Annuler",
        "submit": "Envoyer",
        "form": "Ce formulaire sera transmis à {app}. Ne donne pas de mot de passe ni toute autre "
                "information sensible.",
        "drop_one": "Dépose un fichier ici ou {browse}", "drop_many": "Dépose des fichiers ici ou {browse}",
        "browse": "parcours-les", "upto": "Jusqu’à {count} fichiers", "single": "1 fichier",
        "spoiler": "Spoiler",
        "user": "membre", "role": "rôle", "channel": "salon",
    },
}


def client_text(key: str, locale: str) -> str:
    return CLIENT_TEXT["fr" if locale.startswith("fr") else "en"][key]


class Names:
    """Names shown for ``<@id>``, ``<@&id>`` and ``<#id>``.

    An id nobody registered gets a neutral name ("@user"): a preview never
    needs the real server.
    """

    def __init__(self) -> None:
        self.users: Dict[str, str] = {}
        self.roles: Dict[str, Tuple[str, int]] = {}
        self.channels: Dict[str, Tuple[str, int]] = {}

    def user(self, user_id: str, locale: str) -> str:
        return self.users.get(str(user_id)) or client_text("user", locale)

    def role(self, role_id: str, locale: str) -> Tuple[str, int]:
        return self.roles.get(str(role_id)) or (client_text("role", locale), 0)

    def channel(self, channel_id: str, locale: str) -> Tuple[str, int]:
        return self.channels.get(str(channel_id)) or (client_text("channel", locale), 0)


@dataclass
class RenderContext:
    assets: Assets
    names: Names = field(default_factory=Names)
    locale: str = "en-US"
    now: datetime = NOW
    app_name: str = "Moddy"
    #: ``--command``: the "X used /command" line above the message.
    command: Optional[str] = None
    user_name: str = "Jules"
    ephemeral: bool = False
    reveal_spoilers: bool = False
    #: Draw every Collapsible open.
    expand: bool = False
    #: 1-based position of the select / "…" menu / colour picker drawn open.
    open_index: Optional[int] = None

    def text(self, key: str) -> str:
        return client_text(key, self.locale)
