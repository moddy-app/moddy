"""
Automod module — AI-assisted moderation of problematic messages.

This module is the **caller** described in ``docs/features/AUTOMOD.md``: it owns
configuration and *applies* the decisions produced by the detection pipeline
(``automod/``). The pipeline only decides; this module deletes / warns / mutes /
bans, records cases (with evidence) through :class:`CaseService`, logs to the
configured channel, and re-submits messages nano flagged for re-check.

Scalability
-----------
The module dispatches each message to a set of **features**. Today the only
feature is ``content`` (insults / problematic messages via the AI funnel).
Future detectors — anti-link, anti-invite, anti-spam, anti-raid — plug in by
adding an :class:`AutomodFeature` subclass to ``FEATURE_CLASSES``; they emit the
same :class:`~automod.schemas.Decision` objects and reuse the shared
application / case / logging path below. No other file needs to change.

Config (stored in ``guilds.data.modules.automod``)::

    {
      "state": "active" | "simulation" | "paused",   # generic module state (docs/guides/MODULE_SYSTEM.md);
                                         # legacy root "enabled": false / "dry_run": true are
                                         # migrated on load (paused wins), dropped on next save
      "notify_channel_id": 123 | null,
      "ignore_moderators": true,
      "severity": 3,                     # 1–5 detection/severity dial
      "max_action": "ban",              # barème hard ceiling: warn|mute|ban
      "categories_desactivees": [],      # LEGACY kill-switch (read, migrated into "sanctions")
      "sanctions": {},                   # per-infraction policy: actions, exact timeout,
                                         # approval option (automod/infractions.py)
      "infractions_perso": [],           # server-defined infractions (automod/custom_infractions.py)
      "features": {
        "content": {
          "enabled": true,
          "exempt_roles": [<role_id>, ...],
          "exempt_channels": [<channel_id>, ...]
        },
        "profile": {                     # member profiles: run by member events
          "enabled": false, "exempt_roles": [], "exempt_channels": [],  # (unused)
          "avatar": true, "banner": true, "pseudo": true
        }
      }
    }

The sanction itself is not decided by nano: the detection pipeline only
*qualifies* the message (category + gravity + confidence) and the deterministic
barème (``automod/bareme.py``) computes the sanction cran from that
qualification, the member's recidivism history and the guild config. See
``docs/features/AUTOMOD.md`` §2bis.
"""

from __future__ import annotations

import asyncio
from utils.background import spawn
import dataclasses
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import discord

from modules.module_manager import (
    STATE_ACTIVE, STATE_KEY, STATE_PAUSED, STATE_SIMULATION, ModuleBase, normalize_state,
)
from automod import (
    get_engine, Decision, TargetMessage, ContextMessage, AuthorHistory,
)
from automod import constants as ac
from automod import bareme as ab
from automod import actions as act
from automod import approvals
from automod import infractions
from automod import custom_infractions
from automod import image_policy as aip
from automod import relations as ar
from automod import scam_anchors
from automod.schemas import (
    ImageMeta, ORIGINE_IMAGE_HASH, ORIGINE_IMAGE_NSFW, ORIGINE_IMAGE_OCR,
    ORIGINE_PROFIL_AVATAR, ORIGINE_PROFIL_BANNIERE, ORIGINE_PROFIL_PSEUDO,
)
from utils import global_sanctions
from utils.automod_render import infraction_label, label_in_text
from utils.i18n import t
from utils.members import get_or_fetch_member
from utils.moderation_cases import IssuerType, SanctionAction, EventType, AuthorType

logger = logging.getLogger("moddy.modules.automod_ai")

# Mute (Discord timeout) duration per decided gravity. Capped at 28 days.
_MUTE_DURATIONS = {
    "basse": timedelta(minutes=10),
    "moyenne": timedelta(hours=1),
    "haute": timedelta(days=1),
    "critique": timedelta(days=7),
}

# Map a pipeline action to a case SanctionAction (None = not a sanction).
_ACTION_TO_SANCTION = {
    "warn": SanctionAction.WARN,
    "mute": SanctionAction.MUTE,
    "ban": SanctionAction.BAN,
    "supprimer": None,
}

# Re-verification safety caps.
_MAX_REVERIFY = 5

# Below this length, skip the (cost-bearing) embedding step; explicit short
# insults are already caught by the regex blocklist.
_MIN_EMBED_LENGTH = 4


# ===========================================================================
# Feature framework (the scalable seam)
# ===========================================================================

class AutomodFeature:
    """Base class for an automod detector feature."""

    feature_id: str = "base"
    #: Whether ``on_message`` runs this feature on every message. The profile
    #: feature is driven by member events instead.
    ON_MESSAGE: bool = True

    def __init__(self, module: "AutomodModule", config: Dict[str, Any]):
        self.module = module
        self.bot = module.bot
        self.guild_id = module.guild_id
        self.config = config or {}

    @property
    def enabled(self) -> bool:
        return bool(self.config.get("enabled", False))

    def is_exempt(self, message: discord.Message) -> bool:
        """Per-feature role / channel exemptions."""
        exempt_channels = set(self.config.get("exempt_channels", []))
        if message.channel.id in exempt_channels:
            return True
        # Also exempt the parent of a thread.
        parent_id = getattr(message.channel, "parent_id", None)
        if parent_id and parent_id in exempt_channels:
            return True
        exempt_roles = set(self.config.get("exempt_roles", []))
        if exempt_roles and isinstance(message.author, discord.Member):
            if any(r.id in exempt_roles for r in message.author.roles):
                return True
        return False

    async def process(self, message: discord.Message) -> List[Decision]:
        raise NotImplementedError


class ContentModerationFeature(AutomodFeature):
    """Insults / problematic messages, via the AI detection funnel."""

    feature_id = "content"

    async def process(self, message: discord.Message) -> List[Decision]:
        engine = get_engine(self.bot)
        decisions: List[Decision] = []

        # Skip the embedding step for very short content (blocklist already
        # covers explicit short insults) to save API calls.
        content = message.content or ""
        custom = self.module.infractions_perso
        if (len(content.strip()) < _MIN_EMBED_LENGTH
                and engine.blocklist.match(content) is None
                and custom_infractions.match_keywords(content, custom) is None):
            return decisions

        target = TargetMessage(
            id=str(message.id),
            author_id=str(message.author.id),
            content=content,
        )
        history = await self.module.build_author_history(message.author.id)

        decision = await engine.analyze(
            target,
            guild_id=self.guild_id,
            guild_name=message.guild.name if message.guild else "",
            author_history=history,
            fetch_context=self.module.make_context_loader(message),
            is_bot=message.author.bot,
            is_system=message.type not in (discord.MessageType.default, discord.MessageType.reply),
            severity=self.module.severity,
            response_language=self.module.response_language(message.guild),
            channel_id=message.channel.id,
            # Session 5: trusted relationship block (familiarity + target
            # reaction) when this message has an identifiable target.
            relation_fn=self.module.make_relation_provider(message),
            # Session 7: server precedents — match this message against the
            # guild's past human rulings (learned local culture).
            precedents_fn=self.module.make_precedents_provider(),
            # The server's own infraction types (keywords + similarity routing,
            # nano P-ids). The OCR path below deliberately does not get them:
            # image text is only read for the scam pre-rules, not for rules.
            custom_infractions=custom,
        )
        if decision is not None:
            decisions.append(decision)

        # One level of re-verification for messages nano flagged.
        if decision is not None and decision.a_reverifier:
            decisions.extend(await self._reverify(message, decision.a_reverifier))

        return decisions

    async def _reverify(self, origin: discord.Message, ids: List[str]) -> List[Decision]:
        engine = get_engine(self.bot)
        out: List[Decision] = []
        channel = origin.channel
        for raw_id in ids[:_MAX_REVERIFY]:
            try:
                msg_id = int(raw_id)
            except (TypeError, ValueError):
                continue
            if msg_id == origin.id:
                continue
            try:
                msg = await channel.fetch_message(msg_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                continue
            if msg.author.bot:
                continue
            target = TargetMessage(
                id=str(msg.id), author_id=str(msg.author.id), content=msg.content or "",
            )
            history = await self.module.build_author_history(msg.author.id)
            decision = await engine.analyze(
                target,
                guild_id=self.guild_id,
                guild_name=origin.guild.name if origin.guild else "",
                    author_history=history,
                fetch_context=self.module.make_context_loader(msg),
                force_nano=True,   # already flagged → straight to nano
                severity=self.module.severity,
                response_language=self.module.response_language(origin.guild),
                custom_infractions=self.module.infractions_perso,
            )
            # Do NOT recurse into this decision's a_reverifier (one level only).
            if decision is not None:
                decision.a_reverifier = []
                out.append(decision)
        return out


class _ImageFeature(AutomodFeature):
    """Shared helpers of the two image features (docs/features/AUTOMOD.md §4.2/§4.3).

    The heavy lifting (download, hashing, caches, paid calls) lives in
    ``bot.automod_images`` (``services/automod_image_service.py``); the
    features only apply the per-guild policy and build Decisions.
    """

    def _service(self):
        return getattr(self.bot, "automod_images", None)

    @staticmethod
    def _ages(message: discord.Message) -> tuple:
        """(Discord account age, time on this server) in days — None if unknown."""
        now = datetime.now(timezone.utc)
        author = message.author
        created = getattr(author, "created_at", None)
        joined = getattr(author, "joined_at", None)
        acct = (now - created).total_seconds() / 86400.0 if created else None
        member = (now - joined).total_seconds() / 86400.0 if joined else None
        return acct, member

    def _meta(self, img, att: discord.Attachment, posts) -> ImageMeta:
        return ImageMeta(
            phash=img.phash_hex, dhash=img.dhash_hex, filename=att.filename or "image",
            cross_post=len({c for c, _ in posts}),
            copies=[[int(c), int(m)] for c, m in posts],
        )

    def _image_decision(self, message: discord.Message, meta: ImageMeta, *,
                        sanctionnable: bool, categorie: str, gravite: str,
                        confiance: str, raison: str, explication: str,
                        source: str, score: float, origine: str, decideur: str,
                        doute: Optional[str] = None) -> Decision:
        return Decision(
            message_id=str(message.id), auteur_id=str(message.author.id),
            sanctionnable=sanctionnable, actions=[], categorie=categorie,
            gravite=gravite, raison=raison, explication=explication,
            confiance=confiance, signal_source=source, score_detecteur=score,
            decideur=decideur, origine=origine, image=meta, doute=doute,
        )

    def _known_image_decision(self, message: discord.Message, meta: ImageMeta,
                              categorie: str) -> Decision:
        """A team-validated image: sanctioned on sight (no OCR, no SafeSearch)."""
        locale = self.module.guild_locale(message.guild)
        key = {"arnaque_scam": "known_scam",
               "contenu_choquant": "known_gore"}.get(categorie, "known_nsfw")
        return self._image_decision(
            message, meta, sanctionnable=True, categorie=categorie, gravite="haute",
            confiance="high",
            raison=t(f"modules.automod_ai.image.reason_{key}", locale=locale),
            explication=t("modules.automod_ai.image.explication_known", locale=locale),
            source=ac.SOURCE_IMAGE_HASH, score=1.0, origine=ORIGINE_IMAGE_HASH,
            # "equipe": already ruled by humans — never sent to the mini
            # heavy-sanction confirmation (that one re-reads *text*).
            decideur="equipe",
        )

    @staticmethod
    def _channel_is_nsfw(channel) -> bool:
        checker = getattr(channel, "is_nsfw", None)
        try:
            return bool(checker()) if callable(checker) else False
        except Exception:  # noqa: BLE001
            return False


class ImageScamFeature(_ImageFeature):
    """Crypto / giveaway scam images: known hash → OCR → the text funnel."""

    feature_id = "image_scam"

    async def process(self, message: discord.Message) -> List[Decision]:
        from services.automod_image_service import image_attachments
        from automod.image_hash import KIND_SCAM, VERDICT_ALLOW
        svc = self._service()
        attachments = image_attachments(message)
        if svc is None or not attachments:
            return []

        content = message.content or ""
        acct_age, member_age = self._ages(message)
        text_has_link = "http://" in content or "https://" in content
        text_scam = scam_anchors.score(content).score if content else 0.0
        engine = get_engine(self.bot)
        decisions: List[Decision] = []

        for att in attachments:
            img = await svc.prepare(att)
            if img is None:
                continue
            posts = await svc.record_post(
                self.guild_id, message.author.id, img.phash_hex,
                message.channel.id, message.id)
            meta = self._meta(img, att, posts)

            match = await svc.lookup(img)
            if match is not None:
                if match.entry.verdict == VERDICT_ALLOW:
                    svc.stat("hash_allow")
                    continue
                if match.entry.kind == KIND_SCAM:
                    svc.stat("hash_hit")
                    meta.hash_match = match.as_dict()
                    decisions.append(self._known_image_decision(message, meta, "arnaque_scam"))
                    break
                continue  # a known NSFW image is the image_nsfw feature's call

            cached = await svc.cached_verdict("scam", img.phash_hex)
            if cached is not None:
                svc.stat("cache_hit")
                text = str(cached.get("text") or "")
            else:
                risk, reasons = aip.scam_risk_score(aip.ScamRiskInput(
                    account_age_days=acct_age, member_age_days=member_age,
                    image_count=len(attachments), text_empty=not content.strip(),
                    text_has_link=text_has_link, text_scam_score=text_scam,
                    cross_post=meta.cross_post,
                    looks_like_screenshot=img.looks_like_screenshot,
                ))
                if risk < ac.SCAM_RISK_THRESHOLD and not self.config.get("scan_all"):
                    svc.stat("skip_prerules")
                    continue
                text = await svc.ocr(img, guild_id=self.guild_id)
                if text is None:
                    continue  # OCR unavailable: an unread image is never sanctioned
                await svc.store_verdict("scam", img.phash_hex, {"text": text[:4000]})

            text = text.strip()
            if len(text) < 8:
                continue
            anchors = scam_anchors.score(text)
            meta.ancres = list(anchors.anchors)
            meta.score_ancres = anchors.score

            target = TargetMessage(
                id=str(message.id), author_id=str(message.author.id),
                content=text[:2000], origine=ORIGINE_IMAGE_OCR,
            )
            decision = await engine.analyze(
                target,
                guild_id=self.guild_id,
                guild_name=message.guild.name if message.guild else "",
                    author_history=await self.module.build_author_history(message.author.id),
                fetch_context=self.module.make_context_loader(message),
                severity=self.module.severity,
                response_language=self.module.response_language(message.guild),
                precedents_fn=self.module.make_precedents_provider(),
            )
            if decision is None:
                continue
            decision.image = meta
            decisions.append(decision)
            if decision.sanctionnable:
                break
        return decisions


class _SafeSearchFeature(_ImageFeature):
    """One SafeSearch axis as its own feature (docs/features/AUTOMOD.md §4.3).

    ``image_nsfw`` (sexual content) and ``image_gore`` (gore / graphic
    violence) are independent toggles but read the SAME SafeSearch result:
    the likelihoods are cached per image hash (Redis + in-process), so an image
    costs one call even when both features are on.
    """

    AXIS = aip.AXIS_NSFW
    CATEGORY = "contenu_nsfw"
    HASH_KIND = "nsfw"
    REASON = "nsfw"          # i18n suffix: reason_<x> / explication_<x> / reason_known_<x>
    SCORE_AXIS = "adult"     # SafeSearch field shown on the card / used as score

    async def process(self, message: discord.Message) -> List[Decision]:
        from services.automod_image_service import image_attachments
        from automod.image_hash import VERDICT_ALLOW
        svc = self._service()
        attachments = image_attachments(message)
        if svc is None or not attachments:
            return []
        # Age-restricted channels are where this content belongs.
        if self._channel_is_nsfw(message.channel):
            return []

        acct_age, member_age = self._ages(message)
        locale = self.module.guild_locale(message.guild)
        decisions: List[Decision] = []

        for att in attachments:
            img = await svc.prepare(att)
            if img is None:
                continue
            posts = await svc.record_post(
                self.guild_id, message.author.id, img.phash_hex,
                message.channel.id, message.id)
            meta = self._meta(img, att, posts)

            match = await svc.lookup(img)
            if match is not None:
                if match.entry.verdict == VERDICT_ALLOW:
                    svc.stat("hash_allow")
                    continue
                if match.entry.kind == self.HASH_KIND:
                    svc.stat("hash_hit")
                    meta.hash_match = match.as_dict()
                    decisions.append(self._known_image_decision(message, meta, self.CATEGORY))
                    break
                continue  # known for another axis: that feature's call

            likelihoods = await svc.safesearch_cached(img)
            if likelihoods is not None:
                svc.stat("cache_hit")
            else:
                tier = aip.nsfw_tier(acct_age, member_age, None)
                likelihoods = await svc.safesearch(img, guild_id=self.guild_id, tier=tier)
                if likelihoods is None:
                    continue  # budget/pacing said no, or the call failed

            verdict = aip.safesearch_to_verdict(likelihoods, self.AXIS)
            if not verdict.actionable:
                continue
            meta.safesearch = dict(likelihoods)
            level = str(likelihoods.get(self.SCORE_AXIS, "UNKNOWN"))
            decision = self._image_decision(
                message, meta,
                sanctionnable=verdict.sanctionnable, categorie=self.CATEGORY,
                gravite=verdict.gravite, confiance=verdict.confiance,
                raison=t(f"modules.automod_ai.image.reason_{self.REASON}", locale=locale),
                explication=t(f"modules.automod_ai.image.explication_{self.REASON}",
                              locale=locale, level=level),
                source=ac.SOURCE_SAFESEARCH,
                score={"VERY_LIKELY": 1.0, "LIKELY": 0.8, "POSSIBLE": 0.6}.get(level, 0.4),
                origine=ORIGINE_IMAGE_NSFW, decideur="safesearch", doute=verdict.doute,
            )
            decisions.append(decision)
            if decision.sanctionnable:
                break
        return decisions


class ImageNsfwFeature(_SafeSearchFeature):
    """Sexually explicit images (SafeSearch ``adult`` / ``racy``)."""

    feature_id = "image_nsfw"


class ImageGoreFeature(_SafeSearchFeature):
    """Gore / graphic violence (SafeSearch ``violence``)."""

    feature_id = "image_gore"
    AXIS = aip.AXIS_GORE
    CATEGORY = "contenu_choquant"
    HASH_KIND = "gore"
    REASON = "gore"
    SCORE_AXIS = "violence"


class ProfileFeature(AutomodFeature):
    """Member profiles: avatar, banner and names (nickname / display name / username).

    Driven by member events (``AutomodModule.on_member_join`` / ``on_member_update``
    / ``on_user_update``), never by ``on_message``. ``avatar`` / ``banner`` /
    ``pseudo`` switch each check; ``exempt_channels`` is kept for the common
    config shape but unused (a profile has no channel).
    """

    feature_id = "profile"
    ON_MESSAGE = False

    @property
    def avatar(self) -> bool:
        return bool(self.config.get("avatar", True))

    @property
    def banner(self) -> bool:
        return bool(self.config.get("banner", True))

    @property
    def pseudo(self) -> bool:
        return bool(self.config.get("pseudo", True))

    async def process(self, message: discord.Message) -> List[Decision]:
        return []


FEATURE_CLASSES = {
    ContentModerationFeature.feature_id: ContentModerationFeature,
    ImageNsfwFeature.feature_id: ImageNsfwFeature,
    ImageGoreFeature.feature_id: ImageGoreFeature,
    ImageScamFeature.feature_id: ImageScamFeature,
    ProfileFeature.feature_id: ProfileFeature,
    # Future: "anti_link": AntiLinkFeature, "anti_spam": AntiSpamFeature, ...
}

# Feature-specific keys accepted in ``features.<id>`` besides the common
# {enabled, exempt_roles, exempt_channels}.
FEATURE_EXTRA_KEYS = {
    ImageScamFeature.feature_id: {"scan_all": False},
    ProfileFeature.feature_id: {"avatar": True, "banner": True, "pseudo": True},
}

#: ``features`` blocks that are switches, not detectors (never in
#: ``FEATURE_CLASSES``, never count for "the module runs"). Shades P2-05:
#: ``shade_decisions`` lets a shade *submit* a message to the content funnel
#: (``automod.review_message``); off by default (PLAN §7.6).
SHADE_DECISIONS = "shade_decisions"
SWITCH_FEATURES = (SHADE_DECISIONS,)


# ===========================================================================
# Module
# ===========================================================================

def effective_state(config: Optional[Dict[str, Any]]) -> str:
    """Generic module state (``active`` / ``paused`` / ``simulation``) of a stored config.

    A config with a ``state`` key is read as is. One written before the generic
    state existed is migrated from its legacy flags: ``enabled: false`` is
    ``paused`` (wins), ``dry_run: true`` is ``simulation``, anything else is
    ``active``. The flags are never written back (the panel drops them on the
    next save). Pure, never raises.
    """
    config = config or {}
    if STATE_KEY in config:
        return normalize_state(config.get(STATE_KEY), True)
    if config.get("enabled") is False:
        return STATE_PAUSED
    if config.get("dry_run"):
        return STATE_SIMULATION
    return STATE_ACTIVE


class AutomodModule(ModuleBase):
    """AI-assisted automod. See module docstring."""

    MODULE_ID = "automod_ai"
    CONFIG_DELETABLE = True
    MODULE_NAME = "Automod"
    MODULE_DESCRIPTION = "Modération automatique des messages problématiques (IA)"
    MODULE_EMOJI = "<:shield:1521471376815292498>"
    MODULE_ORDER = 10
    # "simulation" (generic module state) is the former ``dry_run``: the full
    # funnel runs, nothing is applied, a SIMULATION card is posted instead.
    SUPPORTS_SIMULATION = True
    # manage_nicknames: the profile feature resets an inappropriate nickname.
    # attach_files: log / evidence cards re-upload the offending images.
    REQUIRED_BOT_PERMISSIONS = ["manage_messages", "ban_members", "moderate_members",
                                "manage_nicknames", "attach_files"]

    @classmethod
    async def before_config_delete(cls, bot, guild_id: int) -> None:
        """Drop the /config drafts: they would otherwise be merged onto the
        next configuration."""
        from modules.configs.automod_ai_common import draft_clear_guild
        draft_clear_guild(guild_id)

    def __init__(self, bot, guild_id: int):
        super().__init__(bot, guild_id)
        self.notify_channel_id: Optional[int] = None
        self.ignore_moderators: bool = True
        self.severity: int = ac.SEVERITY_DEFAULT
        # v2 barème knobs (session 2).
        self.max_action: str = "ban"          # "warn" | "mute" | "ban"
        self.categories_desactivees: List[str] = []
        #: Normalised per-infraction policy (``sanctions`` config key), with the
        #: legacy ``categories_desactivees`` already folded in.
        self.sanctions: Dict[str, dict] = {}
        #: Normalised server-defined infractions (``infractions_perso`` config
        #: key). Passed to the content funnel; ``sanctions["perso:<id>"]`` keys
        #: that no longer point at one of them are dropped on load.
        self.infractions_perso: List[dict] = []
        #: Shades P2-05: a shade may submit a message for an isolated review.
        self.shade_decisions: bool = False
        self._features: Dict[str, AutomodFeature] = {}
        self._warmup_task: Optional[asyncio.Task] = None

    # -- ModuleBase interface ----------------------------------------------

    @property
    def dry_run(self) -> bool:
        """Shadow mode: run the full funnel but apply nothing -- post a SIMULATION
        card with annotation buttons instead of sanctioning. It IS the generic
        ``simulation`` module state (a stored legacy ``dry_run`` flag is mapped
        onto it by :meth:`apply_state`)."""
        return self.is_simulation

    @classmethod
    def stored_state(cls, config_data: Optional[Dict[str, Any]]) -> str:
        """Generic state, with the legacy ``dry_run`` / ``enabled`` flags mapped
        onto it when the config has no ``state`` key yet (also read by the
        /config main list through ``ModuleManager.get_module_statuses``)."""
        return effective_state(config_data)

    async def load_config(self, config_data: Dict[str, Any]) -> bool:
        try:
            self.config = config_data or {}
            # The former free-text "indications" / "rules" keys (AI guidance) are
            # ignored: custom infractions replace them. A stored value is simply
            # not read (and dropped the next time the config is saved).
            # "notify_channel_id" replaces the legacy "log_channel_id".
            self.notify_channel_id = self.config.get("notify_channel_id", self.config.get("log_channel_id"))
            self.ignore_moderators = bool(self.config.get("ignore_moderators", True))
            self.severity = ac.clamp_severity(self.config.get("severity", ac.SEVERITY_DEFAULT))

            # v2 barème config.
            max_action = str(self.config.get("max_action", "ban") or "ban")
            self.max_action = max_action if max_action in ("warn", "mute", "ban") else "ban"
            raw_sanctions = self.config.get("sanctions")
            legacy = [str(c) for c in (self.config.get("categories_desactivees", []) or [])]
            self.infractions_perso = custom_infractions.normalize(
                self.config.get("infractions_perso"))
            # An empty registry accepts any well-formed perso id in
            # ``normalize_sanctions``; the module wants orphans dropped instead.
            norm = infractions.normalize_sanctions(raw_sanctions)
            known_perso = set(custom_infractions.ids(self.infractions_perso))
            norm = {
                cat: entry for cat, entry in norm.items()
                if not infractions.is_perso(cat)
                or infractions.perso_id(cat) in known_perso
            }
            self.sanctions = infractions.merge_legacy_disabled(norm, legacy, raw_sanctions)
            # An explicit ``sanctions[cat].enabled`` wins over the legacy list.
            explicit = raw_sanctions if isinstance(raw_sanctions, dict) else {}
            self.categories_desactivees = [
                c for c in legacy
                if not (isinstance(explicit.get(c), dict) and "enabled" in explicit[c])
            ]
            features_cfg = self.config.get("features", {}) or {}
            switch = features_cfg.get(SHADE_DECISIONS)
            self.shade_decisions = isinstance(switch, dict) and switch.get("enabled") is True
            self._features = {}
            for fid, fclass in FEATURE_CLASSES.items():
                fcfg = features_cfg.get(fid, {})
                self._features[fid] = fclass(self, fcfg)

            # Running / not running comes from the generic ``state`` only (a
            # paused module is switched off by ``apply_state``); the legacy root
            # ``enabled`` flag is migrated by :func:`effective_state`.
            module_on = True
            any_feature_on = any(f.enabled for f in self._features.values())
            # The alert channel is MANDATORY: automod does not run without it.
            has_channel = self.notify_channel_id is not None
            self.enabled = module_on and any_feature_on and has_channel
            return True
        except Exception as e:
            logger.error("Error loading automod config: %s", e, exc_info=True)
            return False

    async def validate_config(self, config_data: Dict[str, Any]) -> tuple[bool, Optional[str]]:
        guild = self.bot.get_guild(self.guild_id)
        if not guild:
            return False, "Serveur introuvable"

        notify_channel_id = config_data.get("notify_channel_id", config_data.get("log_channel_id"))
        if notify_channel_id is not None:
            channel = guild.get_channel(int(notify_channel_id))
            if not channel or not isinstance(channel, discord.TextChannel):
                return False, "Salon d'alertes invalide"

        severity = config_data.get("severity")
        if severity is not None and ac.clamp_severity(severity) != int(severity):
            return False, "Niveau de sévérité invalide (1 à 5)"

        max_action = config_data.get("max_action")
        if max_action is not None and max_action not in ("warn", "mute", "ban"):
            return False, "Action maximale invalide"

        sanctions_err = infractions.validate_sanctions(config_data.get("sanctions"))
        if sanctions_err:
            return False, f"Barème personnalisé invalide ({sanctions_err})"

        perso_err = custom_infractions.validate(config_data.get("infractions_perso"))
        if perso_err:
            return False, f"Infractions personnalisées invalides ({perso_err})"
        known = set(custom_infractions.ids(config_data.get("infractions_perso") or []))
        for cat in (config_data.get("sanctions") or {}):
            if infractions.is_perso(cat) and infractions.perso_id(cat) not in known:
                return False, f"Barème d'une infraction personnalisée inconnue ({cat})"

        features_cfg = config_data.get("features", {}) or {}
        for fid in features_cfg:
            if fid not in FEATURE_CLASSES and fid not in SWITCH_FEATURES:
                return False, f"Fonctionnalité inconnue : {fid}"
        switch = features_cfg.get(SHADE_DECISIONS)
        if switch is not None and not (
                isinstance(switch, dict) and set(switch) <= {"enabled"}
                and isinstance(switch.get("enabled", False), bool)):
            return False, f"Option invalide : {SHADE_DECISIONS}"
        for key in FEATURE_EXTRA_KEYS[ProfileFeature.feature_id]:
            value = (features_cfg.get(ProfileFeature.feature_id) or {}).get(key)
            if value is not None and not isinstance(value, bool):
                return False, f"Option de profil invalide : {key}"
        return True, None

    def get_default_config(self) -> Dict[str, Any]:
        return {
            "notify_channel_id": None,
            "ignore_moderators": True,
            "severity": ac.SEVERITY_DEFAULT,
            "max_action": "ban",
            "categories_desactivees": [],
            "sanctions": {},
            "infractions_perso": [],
            "features": {
                "content": {
                    "enabled": False,
                    "exempt_roles": [],
                    "exempt_channels": [],
                },
                "image_nsfw": {
                    "enabled": False,
                    "exempt_roles": [],
                    "exempt_channels": [],
                },
                "image_gore": {
                    "enabled": False,
                    "exempt_roles": [],
                    "exempt_channels": [],
                },
                "image_scam": {
                    "enabled": False,
                    "exempt_roles": [],
                    "exempt_channels": [],
                    "scan_all": False,
                },
                "profile": {
                    "enabled": False,
                    "exempt_roles": [],
                    "exempt_channels": [],
                    "avatar": True,
                    "banner": True,
                    "pseudo": True,
                },
                SHADE_DECISIONS: {"enabled": False},
            },
        }

    # -- Lifecycle ---------------------------------------------------------

    async def on_enable(self):
        # Warm up the embedding references in the background so the first real
        # message isn't slowed by reference embedding.
        engine = get_engine(self.bot)
        if not engine.embeddings.ready and (self._warmup_task is None or self._warmup_task.done()):
            self._warmup_task = asyncio.create_task(engine.ensure_ready())

    async def on_disable(self):
        if self._warmup_task and not self._warmup_task.done():
            self._warmup_task.cancel()
        self._warmup_task = None

    # -- Event entry point (called by ModuleEvents) ------------------------

    async def on_message(self, message: discord.Message):
        if not self.enabled or not message.guild:
            return
        if message.author.bot or message.webhook_id is not None:
            return
        if not isinstance(message.author, discord.Member):
            return

        # A globally limited (or suspended) server gets no automod at all:
        # Moddy stops moderating for a community it has itself sanctioned.
        # Cached in memory, so this costs nothing on the message hot path.
        if await global_sanctions.is_limited(self.bot, guild_id=self.guild_id):
            return

        # Session 5: feed the relationship graph passively (reply / mention).
        # Done before the moderator exemption so familiarity is built even for
        # messages we will not moderate — it is trusted context, not a sanction.
        try:
            await self._feed_relations(message)
        except Exception as e:
            logger.debug("automod: relation feed failed (guild %s): %s", self.guild_id, e)

        # Global moderator exemption.
        if self.ignore_moderators and message.author.guild_permissions.manage_messages:
            return

        # The owner and anyone Moddy cannot outrank are never moderated: skip
        # before spending a single AI call on them.
        if self._is_protected(message.author):
            return

        for feature in self._features.values():
            if not feature.enabled or not feature.ON_MESSAGE:
                continue
            if feature.is_exempt(message):
                continue
            try:
                decisions = await feature.process(message)
            except Exception as e:
                logger.error(
                    "automod feature %s failed (guild %s): %s",
                    feature.feature_id, self.guild_id, e, exc_info=True,
                )
                continue
            handled = False
            for decision in decisions:
                try:
                    await self.apply_decision(message, decision)
                except Exception as e:
                    logger.error(
                        "automod apply_decision failed (guild %s): %s",
                        self.guild_id, e, exc_info=True,
                    )
                if (decision.sanctionnable and not self.dry_run
                        and str(decision.message_id) == str(message.id)
                        and "supprimer" in (decision.actions or [])):
                    handled = True
            # The message is gone: the remaining features have nothing to judge
            # (and must not sanction the same message twice).
            if handled:
                break

        # Budget guard (session 4): if this guild has just crossed its daily nano
        # soft cap, post a one-off notice that sensitivity is reduced for today.
        try:
            if get_engine(self.bot).pop_budget_notice(self.guild_id):
                await self._notify_budget_reduced(message.guild)
        except Exception as e:
            logger.debug("automod: budget notice failed (guild %s): %s", self.guild_id, e)

    # -- Providers for the pipeline ----------------------------------------

    def make_context_loader(self, message: discord.Message):
        """Return an async ``(n) -> list[ContextMessage]`` for this message."""
        channel = message.channel

        async def loader(n: int) -> List[ContextMessage]:
            out: List[ContextMessage] = []
            try:
                async for prev in channel.history(limit=n, before=message):
                    if prev.author.bot:
                        continue
                    if not (prev.content or "").strip():
                        continue
                    out.append(ContextMessage(
                        id=str(prev.id),
                        author_id=str(prev.author.id),
                        content=prev.content,
                    ))
            except (discord.Forbidden, discord.HTTPException):
                return []
            out.reverse()  # oldest → newest
            return out

        return loader

    async def _build_context_text(self, message: discord.Message, n: int = 15) -> str:
        """Snapshot of the channel context (what nano sees) for the appeal file.

        Oldest → newest preceding messages, then the offending message marked
        with ``>>>``. Stored on the case so reviewers get the full picture.
        """
        lines: List[str] = []
        try:
            async for prev in message.channel.history(limit=n, before=message):
                if not (prev.content or "").strip():
                    continue
                name = getattr(prev.author, "display_name", str(prev.author))
                stamp = prev.created_at.strftime("%Y-%m-%d %H:%M")
                lines.append(f"[{stamp}] {name} ({prev.author.id}): {prev.content}")
        except (discord.Forbidden, discord.HTTPException):
            lines = []
        lines.reverse()
        name = getattr(message.author, "display_name", str(message.author))
        stamp = message.created_at.strftime("%Y-%m-%d %H:%M")
        lines.append(f"[{stamp}] >>> {name} ({message.author.id}): {message.content}")
        return "\n".join(lines)

    async def build_author_history(self, user_id: int) -> AuthorHistory:
        """Fetch the author's case/sanction history from the DB.

        Includes ``messages_deja_moderes`` (messages this author already had
        actioned by automod in this guild) so nano never re-sanctions the
        current message for conduct already handled in an earlier one.
        """
        if not self.bot.db:
            return AuthorHistory()
        try:
            total = await self.bot.db.count_subject_cases("discord_user", user_id)
            active = await self.bot.db.get_active_subject_sanctions(
                "discord_user", user_id, case_type="guild",
            )
            recent = []
            for s in active[:5]:
                created = s.get("created_at")
                recent.append({
                    "type": s.get("action", ""),
                    "date": created.strftime("%Y-%m-%d") if created else "",
                    "raison": (s.get("note") or "")[:120],
                })
            already = await self.bot.db.list_automod_evidence_message_ids(
                user_id, self.guild_id, limit=25,
            )
            return AuthorHistory(
                cases_total=int(total or 0),
                sanctions_recentes=recent,
                messages_deja_moderes=already,
            )
        except Exception as e:
            logger.error("automod: failed to build author history: %s", e)
            return AuthorHistory()

    # -- Relationship graph & target reaction (session 5) ------------------

    def _relation_store(self) -> ar.RelationStore:
        """A fresh store bound to the bot's Redis client (inert without it)."""
        return ar.RelationStore(getattr(self.bot, "redis", None))

    def _identify_target(self, message: discord.Message) -> Optional[int]:
        """The single member this message is aimed at (reply target or mention).

        Returns None when there is no unambiguous human target — a broadcast or a
        message mentioning several people carries no "how did the target react"
        signal, so no relation block is built.
        """
        author_id = message.author.id
        ref = getattr(message, "reference", None)
        resolved = getattr(ref, "resolved", None) if ref else None
        if isinstance(resolved, discord.Message):
            ra = resolved.author
            if ra and not ra.bot and ra.id != author_id:
                return ra.id
        humans = [u for u in getattr(message, "mentions", [])
                  if not u.bot and u.id != author_id]
        if len(humans) == 1:
            return humans[0].id
        return None

    async def _feed_relations(self, message: discord.Message) -> None:
        """Passively record reply / mention interactions for the pair graph."""
        store = self._relation_store()
        if store.redis is None or not ac.RELATION_ENABLED:
            return
        author_id = message.author.id
        targets = set()
        ref = getattr(message, "reference", None)
        resolved = getattr(ref, "resolved", None) if ref else None
        if isinstance(resolved, discord.Message):
            ra = resolved.author
            if ra and not ra.bot and ra.id != author_id:
                targets.add(ra.id)
        for u in getattr(message, "mentions", []):
            if not u.bot and u.id != author_id:
                targets.add(u.id)
        for tid in targets:
            await store.record_message(self.guild_id, author_id, tid)

    async def on_reaction(self, reaction: discord.Reaction, user) -> None:
        """A friendly / laughter reaction on another member's message (~0 cost).

        Wired through the non-raw ``on_reaction_add`` listener, which only fires
        for messages already in the cache — so this never costs an API fetch.
        """
        if getattr(user, "bot", False):
            return
        if not ac.RELATION_ENABLED:
            return
        msg = reaction.message
        author = msg.author if msg else None
        if not author or getattr(author, "bot", False) or author.id == user.id:
            return
        if not getattr(msg, "guild", None) or msg.guild.id != self.guild_id:
            return
        if not ar.is_positive_emoji(str(reaction.emoji)):
            return
        store = self._relation_store()
        if store.redis is None:
            return
        await store.record_positive_reaction(self.guild_id, user.id, author.id)

    def make_relation_provider(self, message: discord.Message):
        """Build the lazy ``relation_fn`` for the pipeline, or None.

        Returns None when there is no identifiable target or no Redis: the
        pipeline then judges the message with no relation block (strictly — a
        missing relation can only make nano stricter, never laxer).
        """
        if not ac.RELATION_ENABLED:
            return None
        store = self._relation_store()
        if store.redis is None:
            return None
        target_id = self._identify_target(message)
        if target_id is None:
            return None
        author_id = message.author.id

        async def provider(observe_reaction: bool) -> Optional[dict]:
            counters = await store.get(self.guild_id, author_id, target_id)
            reaction_cible = ac.REACTION_AUCUNE
            if observe_reaction:
                try:
                    reaction_cible = await self._observe_target_reaction(message, target_id)
                except Exception as e:
                    logger.debug("automod: reaction observation failed: %s", e)
            return ar.build_relation_payload(counters, reaction_cible)

        return provider

    def make_precedents_provider(self):
        """Build the lazy ``precedents_fn`` for the pipeline, or None.

        Delegates to the shared :class:`PrecedentService`, which matches this
        message against the guild's learned human rulings (session 7). Returns
        None (no precedent block) when precedents are disabled or there is no DB.
        """
        if not ac.PRECEDENTS_ENABLED:
            return None
        svc = getattr(self.bot, "precedents", None)
        if svc is None:
            return None
        return svc.make_provider(self.guild_id)

    async def _observe_target_reaction(self, message: discord.Message,
                                       target_id: int) -> str:
        """Wait the reaction window, then classify how the target reacted.

        Observes the target's replies after the offending message: laughter →
        ``banter_reciproque``; a reply that itself trips the blocklist →
        ``conflit_reciproque``; the target having left the channel/guild →
        ``detresse_possible``; nothing → ``aucune``. The 20 s latency on an
        automod sanction is invisible to users and worth a lot of precision.
        """
        await asyncio.sleep(ac.REACTION_WAIT_SECONDS)
        replies: List[str] = []
        try:
            async for m in message.channel.history(limit=15, after=message):
                if int(m.author.id) == int(target_id) and (m.content or "").strip():
                    replies.append(m.content)
        except (discord.Forbidden, discord.HTTPException):
            pass

        target_gone = False
        guild = message.guild
        if guild is not None:
            # Must be an authoritative answer: guilds are not chunked at startup
            # (config.CHUNK_GUILDS_AT_STARTUP), so a plain cache miss would be
            # read as "the target left", feeding a false signal into the
            # target-reaction classifier and therefore into a sanction.
            target_gone = await get_or_fetch_member(guild, int(target_id)) is None

        engine = get_engine(self.bot)
        aggressive = sum(1 for r in replies if engine.blocklist.match(r) is not None)
        return ar.classify_target_reaction(
            replies, target_gone=target_gone, aggressive_hits=aggressive)

    # -- Barème (deterministic sanction scale) -----------------------------

    async def _member_sanctions(self, user_id: int) -> List[ab.SanctionPassee]:
        """Recidivism input for the barème: this member's recent guild sanctions.

        180 days is enough — past that the half-life decay (0.5^4 ≈ 6 %) makes a
        sanction negligible. The current message is NOT here yet (the case is
        recorded *after* the barème runs), so it never inflates its own cran.
        """
        if not self.bot.db:
            return []
        try:
            since = datetime.now(timezone.utc) - timedelta(days=180)
            rows = await self.bot.db.list_member_sanctions(
                self.guild_id, user_id, since=since,
            )
        except Exception as e:
            logger.error("automod: failed to load member sanctions: %s", e)
            return []
        out: List[ab.SanctionPassee] = []
        for r in rows:
            out.append(ab.SanctionPassee(
                categorie=r.get("categorie") or "",
                gravite=r.get("gravite") or "moyenne",
                date=r.get("date") or datetime.now(timezone.utc),
                source_fiabilite=r.get("source_fiabilite") or "automod",
            ))
        return out

    async def _compute_bareme(self, message: Optional[discord.Message],
                              decision: Decision, *,
                              member: Optional[discord.Member] = None) -> ab.ResultatBareme:
        """Compute the deterministic cran (sanction) for a qualified decision.

        ``message`` is None for a profile decision (``member`` is then given)."""
        sanctions = await self._member_sanctions(int(decision.auteur_id))

        if member is None:
            member = message.guild.get_member(int(decision.auteur_id)) \
                if message is not None and message.guild else None
        anciennete = 0.0
        joined = getattr(member, "joined_at", None) if member else None
        if joined is not None:
            anciennete = max(0.0, (datetime.now(timezone.utc) - joined).total_seconds() / 86400.0)

        config = ab.ConfigBareme(
            max_action=self.max_action,
            categories_desactivees=tuple(self.categories_desactivees),
            sanctions=dict(self.sanctions),
        )
        return ab.calculer(
            decision, sanctions, ab.MembreInfo(anciennete_jours=anciennete),
            severite_guild=self.severity, config=config,
        )

    async def _maybe_confirm_heavy(self, message: Optional[discord.Message],
                                   decision: Decision,
                                   bareme: ab.ResultatBareme, *,
                                   member: Optional[discord.Member] = None
                                   ) -> ab.ResultatBareme:
        """Confirm a heavy nano sanction via mini, or cap it (session 6.3).

        A cran ≥ ``CONFIRM_CRAN_THRESHOLD`` produced by nano is not applied until
        a binary mini senior review confirms the literal text justifies it. On a
        refusal (or a failed call — fail-safe) the sanction is downgraded to
        ``CONFIRM_UNCONFIRMED_CRAN`` (mute 48 h) and the card flags it for a human.
        A mini-decided verdict is trusted as-is (it is already the smart model);
        so is anything below the threshold.
        """
        if bareme.cran < ac.CONFIRM_CRAN_THRESHOLD:
            return bareme
        if getattr(decision, "decideur", "nano") != "nano":
            return bareme  # mini already judged it — no second opinion needed
        try:
            engine = get_engine(self.bot)
            target = TargetMessage(
                id=str(decision.message_id),
                author_id=str(decision.auteur_id),
                content=self._judged_text(message, decision),
                origine=decision.origine
                if decision.origine in (ORIGINE_IMAGE_OCR, ORIGINE_PROFIL_PSEUDO)
                else "texte",
            )
            guild = message.guild if message is not None else (
                member.guild if member is not None else None)
            if message is not None:
                loader = self.make_context_loader(message)
            else:
                async def loader(_n: int):
                    return []   # a name has no conversation around it
            confirme, motif = await engine.confirm_heavy(
                target, decision,
                guild_id=self.guild_id,
                fetch_context=loader,
                response_language=self.response_language(guild),
                custom_infractions=self.infractions_perso,
            )
        except Exception as e:
            logger.error("automod: heavy-sanction confirmation failed: %s", e)
            confirme, motif = False, ""

        if confirme:
            return bareme
        logger.info(
            "automod confirm_refused message_id=%s categorie=%s cran=%s motif=%s",
            decision.message_id, decision.categorie, bareme.cran, motif or "-",
        )
        return ab.appliquer_non_confirme(bareme)

    # Component code → i18n key suffix for the sanction breakdown card. One
    # table, shared with the shadow card, so the two can never drift apart.
    from utils.automod_render import BAREME_LABELS as _BAREME_LABELS

    def _bareme_breakdown(self, bareme: ab.ResultatBareme, locale: str) -> str:
        """A localized, line-by-line explanation of how the cran was reached."""
        lines: List[str] = []
        for c in bareme.composantes:
            label = t(f"modules.automod_ai.bareme.{self._BAREME_LABELS.get(c.code, c.code)}",
                      locale=locale)
            if c.code in ("plancher", "plancher_perso"):
                amount = t("modules.automod_ai.bareme.cran", locale=locale, n=c.delta)
            else:
                amount = f"{'+' if c.delta >= 0 else ''}{c.delta}"
            detail = (f" ({label_in_text(c.detail, locale, self.infractions_perso)})"
                      if c.detail else "")
            lines.append(f"- {label}{detail} · {amount}")
        return "\n".join(lines)

    def _sanction_name(self, bareme: ab.ResultatBareme, locale: str) -> str:
        """Human name of the applied sanction (most punitive action)."""
        for a in ("ban", "kick", "mute", "warn"):
            if a in bareme.actions:
                return t(f"modules.automod_ai.action.{a}", locale=locale)
        return t("modules.automod_ai.action.supprimer", locale=locale)

    # -- Decision application ----------------------------------------------

    def _mark_moddy_initiated(self, user_id: int, action: str):
        """Tell case_sync to skip the audit-log echo of our own action."""
        store = getattr(self.bot, "_moddy_initiated_sanctions", None)
        if store is None:
            store = {}
            self.bot._moddy_initiated_sanctions = store
        store[(self.guild_id, user_id, action)] = time.time()

    async def _delete_offending(self, message: discord.Message,
                                decision: Decision) -> tuple:
        """Delete the offending message and every aggregated fragment.

        Returns ``(deleted_any, errored)``: ``errored`` is True when Discord
        refused a deletion (permission / HTTP error); a message that is simply
        already gone is neither. For a normal decision this is just
        ``decision.message_id``; for an aggregate (fragmented harassment) it is
        every id in ``decision.agregat_de``.
        """
        ids: List[str] = []
        for raw in [decision.message_id, *getattr(decision, "agregat_de", [])]:
            if raw and raw not in ids:
                ids.append(raw)

        deleted_any = False
        errored = False
        # A sanctioned image posted in several channels (cross-post of a
        # compromised account): every copy goes, not just this one.
        image = getattr(decision, "image", None)
        if image is not None and message.guild is not None:
            for channel_id, message_id in (image.copies or []):
                if int(message_id) == message.id:
                    continue
                channel = message.guild.get_channel_or_thread(int(channel_id))
                if channel is None:
                    continue
                try:
                    await channel.get_partial_message(int(message_id)).delete()
                    deleted_any = True
                except discord.NotFound:
                    continue
                except (discord.Forbidden, discord.HTTPException):
                    errored = True

        for raw_id in ids:
            msg = message if str(message.id) == raw_id else None
            if msg is None:
                try:
                    msg = await message.channel.fetch_message(int(raw_id))
                except (discord.NotFound, ValueError):
                    continue
                except (discord.Forbidden, discord.HTTPException):
                    errored = True
                    continue
            try:
                await msg.delete()
                deleted_any = True
            except discord.NotFound:
                continue
            except (discord.Forbidden, discord.HTTPException):
                errored = True
        return deleted_any, errored

    def _judged_text(self, message: Optional[discord.Message], decision: Decision) -> str:
        """The text the decision is about: the aggregate, the OCR of an image,
        a member's name, or the message itself (empty for an avatar / banner)."""
        return (getattr(decision, "agregat_contenu", "")
                or getattr(decision, "contenu_juge", "")
                or (message.content if message is not None else "") or "")

    async def _enqueue_label(self, message: Optional[discord.Message], decision: Decision, *,
                             motif: str, bareme: Optional[ab.ResultatBareme] = None,
                             case_id=None, applied: Optional[List[str]] = None,
                             member: Optional[discord.Member] = None,
                             **extra) -> None:
        """Copy the decision to the Moddy team labeling queue (docs §9).

        Never raises and never blocks the moderation path: labeling is a side
        channel that only teaches the bot (and can revoke a bot sanction).
        """
        labels = getattr(self.bot, "automod_labels", None)
        if labels is None:
            return
        try:
            if member is not None:
                extra["member"] = member   # profile item: there is no message
            await labels.enqueue(
                message=message, decision=decision, motif=motif, bareme=bareme,
                case_id=case_id, applied=applied or [], **extra,
                judged_text=self._judged_text(message, decision),
                # The team panel is English; a custom infraction is shown by
                # the server's own name instead of an opaque `perso:<id>`.
                categorie_label=infraction_label(
                    decision.categorie, "en-US", self.infractions_perso),
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("automod: labeling enqueue failed (guild %s): %s", self.guild_id, e)

    # -- Shades P2-05: a message reported by a shade ------------------------

    def review_blocker(self, message: discord.Message) -> Optional[str]:
        """Why a reported message cannot be reviewed (a reason code), or None.

        The very same exemptions as :meth:`on_message` (a report never reaches
        a message the automod would not have judged on its own): the module
        and its message detector run, the author is a member Moddy may act on,
        neither a bot nor a moderator when they are ignored, outside the
        detector's exempt roles / channels, and the message has text.
        """
        content = self._features.get(ContentModerationFeature.feature_id)
        if not self.enabled or content is None or not content.enabled:
            return "review_unavailable"
        if not self.shade_decisions:
            return "review_disabled"
        author = getattr(message, "author", None)
        if (author is None or getattr(author, "bot", False)
                or getattr(message, "webhook_id", None) is not None
                or not isinstance(author, discord.Member)):
            return "review_not_applicable"
        if self.ignore_moderators and author.guild_permissions.manage_messages:
            return "review_not_applicable"
        if self._is_protected(author) or content.is_exempt(message):
            return "review_not_applicable"
        if not (message.content or "").strip():
            return "review_not_applicable"
        return None

    async def review_reported(self, message: discord.Message) -> str:
        """Judge ONE reported message on its own, then apply like any decision.

        PLAN §7.6: the pipeline reads the message, its context **in its own
        channel** (the same loader as ``on_message``) and the server's rules
        (custom infractions, precedents, severity); nothing of the report —
        neither who reported it, nor what they said, nor the shade's opinion —
        is a parameter here. The sanction is the barème's; a decision the
        pipeline is unsure about (``doute``) is never applied on its own: it
        waits for a moderator (``force_approval``).

        Returns ``"cleared"`` (nothing to sanction: the report is rejected),
        ``"decided"`` (the decision went through :meth:`apply_decision`) or
        ``"skipped"`` (not reviewable any more).
        """
        if self.review_blocker(message) is not None:
            return "skipped"
        engine = get_engine(self.bot)
        target = TargetMessage(id=str(message.id), author_id=str(message.author.id),
                               content=message.content or "")
        history = await self.build_author_history(message.author.id)
        decision = await engine.analyze(
            target,
            guild_id=self.guild_id,
            guild_name=message.guild.name if message.guild else "",
            author_history=history,
            fetch_context=self.make_context_loader(message),
            is_bot=False,
            # Straight to the decision model: a report is the reason to look.
            force_nano=True,
            severity=self.severity,
            response_language=self.response_language(message.guild),
            precedents_fn=self.make_precedents_provider(),
            custom_infractions=self.infractions_perso,
        )
        if decision is None or not decision.sanctionnable:
            if decision is not None and getattr(decision, "doute", None):
                await self._enqueue_label(message, decision, motif="doute")
            return "cleared"
        # One message only: no re-verification of the others it points at.
        decision.a_reverifier = []
        await self.apply_decision(message, decision,
                                  force_approval=bool(getattr(decision, "doute", None)))
        return "decided"

    # -- Hierarchy protection ----------------------------------------------

    @staticmethod
    def _is_protected(member) -> bool:
        """Whether automod must never sanction ``member`` (not an option).

        True for the server owner and for any member whose top role is not
        strictly below Moddy's own: Discord would refuse to act on them anyway,
        and announcing a sanction that cannot happen would be a lie. Such
        members are skipped before any detection, deletion, case or message.
        """
        guild = getattr(member, "guild", None)
        me = getattr(guild, "me", None)
        if guild is None or me is None:
            return True
        if member.id == getattr(guild, "owner_id", None) \
                or member == getattr(guild, "owner", None):
            return True
        return not (me.top_role > member.top_role)

    def _blocker(self, guild, member, permission: str, *, allow_absent: bool = False
                 ) -> Optional[str]:
        """Why an action on ``member`` cannot be attempted (a failure code), or None."""
        me = getattr(guild, "me", None)
        if me is None:
            return act.FAIL_PERMISSION
        if member is None:
            return None if allow_absent else act.FAIL_ABSENT
        if self._is_protected(member):
            return act.FAIL_HIERARCHY
        if not getattr(me.guild_permissions, permission, False):
            return act.FAIL_PERMISSION
        return None

    @staticmethod
    def _forbidden_code(error: "discord.Forbidden", default: str) -> str:
        """Failure code for a 403 on a sanction.

        60003 is Discord's "two-factor required" answer: the bot holds the
        permission, but the server owner has not enabled 2FA on a server that
        demands it for moderation. That is a permission gap to fix, not a role
        hierarchy problem, and the card must say so.
        """
        return act.FAIL_PERMISSION if getattr(error, "code", None) == 60003 else default

    # -- Decision application ----------------------------------------------

    def _message_snapshot(self, message: discord.Message, decision: Decision) -> Dict[str, Any]:
        """What the alert card / case evidence need to know about the message."""
        return {
            "message_id": str(decision.message_id or message.id),
            "channel_id": message.channel.id,
            "jump_url": getattr(message, "jump_url", ""),
            "author_name": getattr(message.author, "display_name", str(message.author)),
            "ts": int(message.created_at.timestamp()),
            "content": self._judged_text(message, decision),
        }

    async def apply_decision(self, message: discord.Message, decision: Decision, *,
                             force_approval: bool = False):
        """Apply a pipeline decision (barème → approval or execution → case).

        ``force_approval`` (Shades P2-05, a reported message the pipeline was
        unsure about): a sanction is never applied on its own, it waits for a
        moderator in the alert channel; without a member to park it on, the
        report is filed (nothing happens).
        """
        if not decision.sanctionnable:
            # Unsure, and nothing applied: the team still gets a copy — the
            # borderline cases are the ones that teach the most.
            if getattr(decision, "doute", None):
                await self._enqueue_label(message, decision, motif="doute")
            return

        # v2 (session 2): nano only QUALIFIED the message; the deterministic
        # barème computes the sanction (cran → actions + duration) from the
        # qualification, the member's recidivism history and the guild config.
        bareme = await self._compute_bareme(message, decision)

        # Session 6.3: a heavy sanction (cran ≥ threshold) decided by nano must
        # pass a binary mini senior review before it is applied. A refusal caps
        # the cran (mute 48 h) and flags the card — a human keeps the last word.
        # Skipped when mini already decided it (ambigu path is already the smart
        # model) or in the kill-switch/deletion-only case.
        bareme = await self._maybe_confirm_heavy(message, decision, bareme)
        if any(c.code == "confirmation_refusee" for c in bareme.composantes) \
                and not getattr(decision, "doute", None):
            decision.doute = "confirmation_refusee"

        decision.actions = list(bareme.actions)
        decision.duree_heures = bareme.duree_heures or 0
        decision.duree_secondes = bareme.duree_secondes or 0
        if not decision.actions:
            return

        # Counted here — after the barème settled the sanction, before shadow
        # mode short-circuits — so a server running in simulation produces the
        # same statistics as one applying them (see docs/infra/STATS.md).
        self.count("decision")
        heaviest = next(
            (a for a in ("ban", "kick", "mute", "warn", "supprimer") if a in decision.actions),
            decision.actions[0],
        )
        stats = getattr(self.bot, "stats", None)
        if stats is not None:
            stats.incr(
                "automod.decision", guild_id=self.guild_id,
                dims={"sanction": heaviest, "dry_run": bool(self.dry_run)},
            )

        # Shadow mode (session 3): run the whole funnel + barème but apply NOTHING
        # — no delete, no sanction, no case, no DM. Post a SIMULATION card with
        # annotation buttons that feed the eval corpus instead.
        if self.dry_run:
            await self._notify_shadow(message, decision, bareme)
            await self._enqueue_label(message, decision, motif="simulation", bareme=bareme)
            return

        guild = message.guild
        member = guild.get_member(int(decision.auteur_id)) if guild else None
        # Never sanction the owner or anyone Moddy cannot outrank: skip cleanly.
        if member is not None and self._is_protected(member):
            logger.debug("automod: skipped protected member %s (guild %s)",
                         member.id, self.guild_id)
            return

        snapshot = self._message_snapshot(message, decision)
        sanctions = act.sanction_actions(decision.actions)
        if force_approval and (not sanctions or member is None):
            # A borderline report never acts on its own, not even a deletion.
            return
        if (bareme.require_approval or force_approval) and sanctions and member is not None:
            await self._request_approval(message, decision, bareme, member, snapshot)
            return

        # 1-3. Execute (delete → Discord sanctions → case), verifying each step.
        outcome = await self._execute_incident(
            guild, member, decision, bareme, snapshot, message=message)

        # 4. Tell the server exactly what happened, then remember the log
        #    message on the case so later appeal updates reply to it.
        log_msg = await self._notify_channel(
            message, decision, bareme, snapshot, outcome)
        if log_msg is not None and outcome.case_id is not None:
            try:
                await self.bot.db.add_event(
                    outcome.case_id, EventType.EVIDENCE.value,
                    author_type=AuthorType.SYSTEM.value,
                    payload={"kind": "automod_log",
                             "channel_id": log_msg.channel.id,
                             "message_id": log_msg.id},
                )
            except Exception as e:
                logger.debug("automod: could not store log ref: %s", e)

        # 5. DM the sanctioned member (like a manual mod action) with the
        #    appeal buttons — only for a sanction that really was recorded.
        if outcome.case_id is not None and outcome.primary_action is not None \
                and member is not None:
            await self._send_sanction_dm(
                member, outcome.case_id, outcome.case_ref, outcome.primary_action,
                outcome.sanction_id, decision, message, snapshot=snapshot)

        # 6. Copy to the Moddy team labeling queue (every sanction). A team
        #    "non sanctionnable" revokes this sanction; nothing else is applied.
        await self._enqueue_label(message, decision, motif="sanction", bareme=bareme,
                                  case_id=outcome.case_id, applied=list(outcome.applied))

    async def _execute_incident(self, guild, member, decision: Decision,
                                bareme: ab.ResultatBareme, snapshot: Dict[str, Any], *,
                                message: Optional[discord.Message] = None,
                                delete_message: bool = True,
                                ) -> approvals.IncidentOutcome:
        """Apply an incident's actions FIRST, verify them, THEN record the case.

        Nothing is announced before it happened: ``outcome.applied`` lists what
        really took effect, ``outcome.failed`` what should have but did not (and
        a reason code). The case only carries the sanctions that were applied
        (a warn counts once its case is recorded), so the record is the truth.
        """
        out = approvals.IncidentOutcome()
        actions = list(decision.actions)

        if "supprimer" in actions and delete_message and message is not None:
            deleted, errored = await self._delete_offending(message, decision)
            if deleted or not errored:
                out.applied.append("supprimer")
            else:
                out.failed["supprimer"] = act.FAIL_PERMISSION

        applied, failed = await self._apply_discord_sanction(
            guild, member, decision, None, actions, user_id=int(decision.auteur_id))
        out.applied.extend(applied)
        out.failed.update(failed)

        # Case: ONE per incident, with only the sanctions that really happened.
        to_record = [a for a in applied if a in ("mute", "ban")]
        if "warn" in actions:
            to_record.append("warn")
        ref, case_id, primary, sanction_id, recorded = await self._record_case(
            message, decision, bareme, member=member, snapshot=snapshot,
            applied=to_record)
        if "warn" in actions:
            if "warn" in recorded:
                out.applied.append("warn")
            else:
                out.failed["warn"] = act.FAIL_CASE
        if any(a in applied for a in ("mute", "ban")) \
                and not any(a in recorded for a in ("mute", "ban")):
            out.failed["case"] = act.FAIL_CASE
        out.case_ref, out.case_id = ref, case_id
        out.primary_action, out.sanction_id = primary, sanction_id
        out.applied = [a for a in act.INTERNAL_ORDER if a in set(out.applied)]
        return out

    async def _apply_discord_sanction(self, guild: Optional[discord.Guild],
                                      member: Optional[discord.Member],
                                      decision: Decision, case_ref: Optional[str],
                                      actions: List[str], *,
                                      user_id: Optional[int] = None) -> tuple:
        """Apply the ban / kick / timeout half of a sanction and VERIFY it.

        Returns ``(applied, failed)``: ``applied`` the internal action names that
        took effect, ``failed`` ``{action: reason code}`` (see
        ``automod.actions.FAIL_REASONS``) for those that were wanted and did
        not. Shared by the message path and the profile path.

        A ban supersedes a kick, which supersedes a timeout. A timeout is
        confirmed against the member the API returns (``timed_out_until``), not
        assumed from the absence of an error.
        """
        applied: List[str] = []
        failed: Dict[str, str] = {}
        uid = user_id or (member.id if member is not None else None)
        removal = "ban" if "ban" in actions else ("kick" if "kick" in actions else None)

        if removal == "ban":
            code = self._blocker(guild, member, "ban_members", allow_absent=True)
            if code is None and member is None and uid is None:
                code = act.FAIL_ABSENT
            if code is not None:
                failed["ban"] = code
            else:
                audit = self._audit_reason(case_ref, self._expiry_for(decision, "ban"),
                                           decision.raison)
                try:
                    self._mark_moddy_initiated(uid, "ban")
                    # A scam account (usually compromised) spams every channel:
                    # its last hour of messages goes with the ban.
                    purge = 3600 if decision.categorie in ab.CATEGORIES_BAN_DIRECT else 0
                    await guild.ban(member if member is not None else discord.Object(id=uid),
                                    reason=audit, delete_message_seconds=purge)
                    applied.append("ban")
                except discord.Forbidden as e:
                    failed["ban"] = self._forbidden_code(e, act.FAIL_HIERARCHY)
                except discord.HTTPException:
                    failed["ban"] = act.FAIL_DISCORD
        elif removal == "kick":
            code = self._blocker(guild, member, "kick_members")
            if code is not None:
                failed["kick"] = code
            else:
                audit = self._audit_reason(case_ref, None, decision.raison)
                try:
                    self._mark_moddy_initiated(member.id, "kick")
                    await guild.kick(member, reason=audit)
                    applied.append("kick")
                except discord.Forbidden as e:
                    failed["kick"] = self._forbidden_code(e, act.FAIL_HIERARCHY)
                except discord.HTTPException:
                    failed["kick"] = act.FAIL_DISCORD
        elif "mute" in actions:
            code = self._blocker(guild, member, "moderate_members")
            if code is None and getattr(
                    getattr(member, "guild_permissions", None), "administrator", False):
                # Discord answers 403 to a timeout on anyone holding Administrator
                # (docs: Modify Guild Member): do not even try, and report it as
                # the "cannot act on this member" case it is.
                code = act.FAIL_HIERARCHY
            if code is not None:
                failed["mute"] = code
            else:
                duration = self._duration_td(decision) or _MUTE_DURATIONS.get(
                    decision.gravite, timedelta(hours=1))
                until = datetime.now(timezone.utc) + duration
                try:
                    self._mark_moddy_initiated(member.id, "mute")
                    updated = await member.edit(
                        timed_out_until=until,
                        reason=self._audit_reason(case_ref, until, decision.raison))
                    # `edit` returns the member as Discord now has it.
                    if updated is None or act.timeout_verified(
                            getattr(updated, "timed_out_until", None), until):
                        applied.append("mute")
                    else:
                        failed["mute"] = act.FAIL_UNVERIFIED
                except discord.Forbidden as e:
                    failed["mute"] = self._forbidden_code(e, act.FAIL_HIERARCHY)
                except discord.HTTPException:
                    failed["mute"] = act.FAIL_DISCORD
        return applied, failed

    # Discord timeout / temporary sanction max (28 days).
    _MAX_DURATION = timedelta(seconds=act.TIMEOUT_MAX_SECONDS)

    def _duration_td(self, decision: Decision) -> Optional[timedelta]:
        """The decided timeout length (exact, clamped to 28 d), or None."""
        seconds = getattr(decision, "duree_secondes", 0) or 0
        if seconds <= 0:
            seconds = (getattr(decision, "duree_heures", 0) or 0) * 3600
        if seconds <= 0:
            return None
        return min(timedelta(seconds=seconds), self._MAX_DURATION)

    def _expiry_for(self, decision: Decision, action: str):
        """Absolute ``expires_at`` for a sanction action (or None = permanent).

        Only a timeout expires (Discord requires a duration for it); warns and
        bans are permanent records.
        """
        if action == "mute":
            return datetime.now(timezone.utc) + (
                self._duration_td(decision)
                or _MUTE_DURATIONS.get(decision.gravite, timedelta(hours=1)))
        return None

    # -- Moderator approval ----------------------------------------------------

    async def _request_approval(self, message: discord.Message, decision: Decision,
                                bareme: ab.ResultatBareme, member: discord.Member,
                                snapshot: Dict[str, Any]) -> None:
        """Park a sanction until a moderator approves it in the alert channel.

        The offending message is deleted right away when the plan includes a
        deletion (removing harmful content is not what needs a second opinion,
        and leaving it up while waiting would defeat the point); everything
        else — warn, timeout, kick, ban, the case, the member's DM — waits for
        the click. The decision is snapshotted in ``automod_pending_approvals``
        so the buttons work after a restart.
        """
        db = getattr(self.bot, "db", None)
        guild = message.guild
        locale = self.guild_locale(guild)
        deleted = False
        if "supprimer" in decision.actions:
            got, _errored = await self._delete_offending(message, decision)
            deleted = got
        snapshot = dict(snapshot, context_text=await self._build_context_text(message))
        files, attachments = self._card_files(decision, snapshot, message.id)
        payload = approvals.build_payload(
            decision, bareme, snapshot, locale=locale, deleted=deleted,
            attachments=attachments)
        approval_id = await db.create_automod_approval(
            guild_id=self.guild_id, user_id=int(decision.auteur_id),
            payload=payload, expires_at=approvals.expiry()) if db else None
        if approval_id is None:
            # Cannot park it durably: do not sanction blindly, tell the team.
            logger.error("automod: could not store an approval (guild %s)", self.guild_id)
            outcome = approvals.IncidentOutcome(
                applied=["supprimer"] if deleted else [],
                failed={a: act.FAIL_DISCORD for a in act.sanction_actions(decision.actions)})
            await self._notify_channel(message, decision, bareme, snapshot, outcome)
            return
        view = self._approval_card(decision, bareme, snapshot, locale,
                                   status="pending", approval_id=approval_id,
                                   attachments=attachments, deleted=deleted)
        channel = self._alert_channel(guild)
        if channel is None:
            await db.claim_automod_approval(approval_id, "expired", None)
            return
        try:
            sent = await channel.send(view=view, files=files,
                                      allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            files = [f for f in files if not f.filename.startswith("image_")]
            view = self._drop_image_gallery(view)
            try:
                sent = await channel.send(view=view, files=files,
                                          allowed_mentions=discord.AllowedMentions.none())
                payload["attachments"].pop("image", None)
            except (discord.Forbidden, discord.HTTPException):
                await db.claim_automod_approval(approval_id, "expired", None)
                return
        except discord.HTTPException:
            await db.claim_automod_approval(approval_id, "expired", None)
            return
        await db.set_automod_approval_card(approval_id, sent.channel.id, sent.id, payload)

    def _approval_card(self, decision, bareme, snapshot, locale, *, status,
                       approval_id=None, attachments=None, deleted=False,
                       outcome=None, decided_by=None):
        from utils.automod_approval_views import render_alert_card
        attachments = attachments or {}
        return render_alert_card(
            locale=locale, decision=decision, bareme=bareme, snapshot=snapshot,
            outcome=outcome, status=status, planned=list(decision.actions),
            seconds=decision.duree_secondes or bareme.duree_secondes,
            infractions_perso=self.infractions_perso, approval_id=approval_id,
            decided_by=decided_by, deleted=deleted,
            text_file=attachments.get("text_file"), image_name=attachments.get("image"))

    async def apply_approval(self, row: Dict[str, Any], moderator) -> "discord.ui.LayoutView":
        """A moderator approved: execute the stored plan and return the new card.

        ``row`` is the claimed (``approved``) database row. The same checks as a
        live sanction run again now (the member may have left, been promoted
        above Moddy, …) and the card reports exactly what happened.
        """
        payload = row.get("payload") or {}
        decision = approvals.decision_from_payload(payload.get("decision"))
        bareme = approvals.bareme_from_payload(payload.get("bareme") or {})
        snapshot = payload.get("snapshot") or {}
        locale = payload.get("locale") or "en-US"
        guild = self.bot.get_guild(int(row["guild_id"]))
        member = await get_or_fetch_member(guild, int(row["user_id"])) if guild else None
        if member is not None and self._is_protected(member):
            outcome = approvals.IncidentOutcome(failed={
                a: act.FAIL_HIERARCHY for a in act.sanction_actions(decision.actions)})
        else:
            # The deletion already happened when the card was posted.
            decision.actions = [a for a in decision.actions if a != "supprimer"]
            outcome = await self._execute_incident(
                guild, member, decision, bareme, snapshot,
                message=None, delete_message=False)
            if payload.get("deleted"):
                outcome.applied.insert(0, "supprimer")
            if outcome.case_id is not None and outcome.primary_action and member is not None:
                await self._send_sanction_dm(
                    member, outcome.case_id, outcome.case_ref, outcome.primary_action,
                    outcome.sanction_id, decision, None, snapshot=snapshot)
        try:
            await self.bot.db.set_automod_approval_result(row["id"], outcome.to_payload())
        except Exception as e:  # noqa: BLE001
            logger.debug("automod: approval result not stored: %s", e)
        self.count("approval_approved")
        return self._approval_card(
            decision, bareme, snapshot, locale, status="approved", outcome=outcome,
            attachments=payload.get("attachments"), deleted=bool(payload.get("deleted")),
            decided_by=getattr(moderator, "id", None))

    async def close_approval(self, row: Dict[str, Any], status: str, moderator
                             ) -> "discord.ui.LayoutView":
        """Rejected (or expired): nothing is sanctioned; return the resolved card."""
        payload = row.get("payload") or {}
        decision = approvals.decision_from_payload(payload.get("decision"))
        bareme = approvals.bareme_from_payload(payload.get("bareme") or {})
        self.count("approval_" + status)
        return self._approval_card(
            decision, bareme, payload.get("snapshot") or {}, payload.get("locale") or "en-US",
            status=status, attachments=payload.get("attachments"),
            deleted=bool(payload.get("deleted")),
            decided_by=getattr(moderator, "id", None) if status == "rejected" else None)

    def _audit_reason(self, case_ref: Optional[str], expires_at, reason: str) -> str:
        """Discord audit-log reason, identical in shape to manual sanctions.

        Mirrors ``cogs.moderation_commands._build_discord_reason``:
        ``[<ref>] @<mod> (<expiry>) : <reason>``.
        """
        ref = case_ref or "Automod"
        mod_name = self.bot.user.name if self.bot.user else "Moddy"
        expiry = expires_at.strftime("%Y-%m-%d %H:%M UTC") if expires_at else "Permanent"
        return f"[{ref}] @{mod_name} ({expiry}) : {reason}"[:512]

    async def _record_case(self, message: Optional[discord.Message], decision: Decision,
                           bareme: Optional[ab.ResultatBareme] = None, *,
                           member: Optional[discord.Member] = None,
                           case_reason: Optional[str] = None,
                           profile: Optional[dict] = None,
                           snapshot: Optional[Dict[str, Any]] = None,
                           applied: Optional[List[str]] = None):
        """Open ONE guild case for this incident, attach its sanctions + evidence.

        Each automod incident is its own case: the first sanction opens a fresh
        case (``link_open=False``) and any further sanctions of the same decision
        are added to *that* case. This avoids every future automod action piling
        onto one ever-open folder (which also kept reusing the same reference).

        Returns ``(case_ref, case_id, primary_action, primary_sanction_id,
        recorded)`` so the caller can DM the member an appealable notice.
        ``primary_action`` is the most punitive recorded sanction (ban > mute >
        warn) and ``recorded`` lists every sanction that really was written.

        ``applied`` limits the case to the sanctions that really took effect
        (the truth, not the plan); it defaults to the decided actions. A kick is
        not a case sanction (``SanctionAction`` has no kick). ``snapshot``
        describes the offending message when it is no longer available (a
        sanction approved later).

        A profile decision has no message: ``member`` is given instead, and
        ``profile`` (``kind`` / ``origine`` / ``extrait`` / ``asset_key`` /
        ``asset_url``) describes what was judged.
        """
        if not getattr(self.bot, "cases", None):
            return None, None, None, None, []

        # Decided actions that are real sanctions (deletion is not a sanction),
        # ordered most-punitive first so the case opens on the primary sanction.
        order = {"ban": 3, "mute": 2, "warn": 1}
        sanction_actions = sorted(
            [a for a in (applied if applied is not None else decision.actions)
             if _ACTION_TO_SANCTION.get(a) is not None],
            key=lambda a: order.get(a, 0), reverse=True,
        )
        if not sanction_actions:
            return None, None, None, None, []  # deletion-only: no case folder

        # Factual reason (issuer already identifies automod — no "[Automod]" noise).
        # A custom infraction shows its server-authored name, never the raw id.
        guild = message.guild if message is not None else (
            member.guild if member is not None else self.bot.get_guild(self.guild_id))
        categorie_label = infraction_label(
            decision.categorie, self.guild_locale(guild), self.infractions_perso)
        case_reason = (case_reason or decision.raison or categorie_label
                       or "Message problématique")[:480]
        # An aggregate decision judged the concatenation of several fragments;
        # show that combined text as the evidence extract. A profile case quotes
        # the judged name, or the avatar / banner URL.
        if profile is not None:
            extrait = (profile.get("extrait") or "")[:1500]
        elif message is None and snapshot:
            extrait = (snapshot.get("content") or "")[:1500]
        else:
            extrait = self._judged_text(message, decision)[:1500]
        note = f"Automod · {categorie_label} · {decision.gravite}"

        case_ref = case_id = None
        primary_action = None
        primary_sanction_id = None
        recorded: List[str] = []
        for idx, action in enumerate(sanction_actions):
            expires_at = self._expiry_for(decision, action)
            if idx == 0:
                # First sanction → open a brand-new case for this incident.
                result = await self.bot.cases.record_sanction(
                    "guild",
                    subject_id=int(decision.auteur_id),
                    action=_ACTION_TO_SANCTION[action],
                    reason=case_reason,
                    issuer_type=IssuerType.AUTOMOD,
                    issuer_id=self.bot.user.id if self.bot.user else None,
                    scope_id=self.guild_id,
                    expires_at=expires_at,
                    note=note,
                    link_open=False,
                )
                if not result:
                    continue
                case_id = result["id"]
                case_ref = result["reference"]
                primary_action = action
                primary_sanction_id = result.get("sanction_id")
                recorded.append(action)
            else:
                # Further sanctions of the SAME decision → same case folder.
                if case_id is None:
                    continue
                try:
                    await self.bot.db.add_sanction(
                        case_id, _ACTION_TO_SANCTION[action].value,
                        IssuerType.AUTOMOD.value,
                        self.bot.user.id if self.bot.user else None,
                        expires_at=expires_at, note=note,
                    )
                    recorded.append(action)
                except Exception as e:  # noqa: BLE001
                    logger.error("automod: could not add %s sanction to case %s: %s",
                                 action, case_ref, e)

        # Attach the offending message (or profile) as evidence on the case.
        if case_id is not None:
            if message is not None or (snapshot and profile is None):
                if message is not None:
                    jump = getattr(message, "jump_url", "")
                    context_text = await self._build_context_text(message)
                    channel_id = message.channel.id
                    author_name = getattr(message.author, "display_name", str(message.author))
                    ts = int(message.created_at.timestamp())
                else:
                    jump = snapshot.get("jump_url", "")
                    context_text = snapshot.get("context_text", "")
                    channel_id = snapshot.get("channel_id")
                    author_name = snapshot.get("author_name") or str(decision.auteur_id)
                    ts = snapshot.get("ts") or int(time.time())
                evidence = (
                    f"Message de <@{decision.auteur_id}> (`{decision.auteur_id}`) dans "
                    f"<#{channel_id}> :\n"
                    f"> {extrait or '*(vide)*'}\n\n"
                    f"Détection : `{decision.signal_source}` · catégorie `{categorie_label}` "
                    f"· gravité `{decision.gravite}` · score `{decision.score_detecteur:.2f}` "
                    f"· confiance `{decision.confiance}`"
                    + (f"\n[Aller au message]({jump})" if jump else "")
                )
                where = {
                    "message_id": decision.message_id,
                    "channel_id": channel_id,
                    "jump_url": jump,
                    "author_name": author_name,
                    "ts": ts,
                    "context_text": context_text,
                }
            else:
                # Profile evidence: no message, no channel, no jump link.
                profile = profile or {}
                evidence = (
                    f"Profil de <@{decision.auteur_id}> (`{decision.auteur_id}`) "
                    f"({profile.get('kind', 'profil')}) :\n"
                    f"> {extrait or '*(vide)*'}\n\n"
                    f"Détection : `{decision.signal_source}` · catégorie `{categorie_label}` "
                    f"· gravité `{decision.gravite}` · score `{decision.score_detecteur:.2f}` "
                    f"· confiance `{decision.confiance}`"
                )
                where = {
                    "author_name": getattr(member, "display_name", str(decision.auteur_id)),
                    "ts": int(time.time()),
                    "profil": {k: profile.get(k) for k in ("kind", "asset_key", "asset_url")
                               if profile.get(k)},
                    **({"categorie_nano": decision.categorie_origine}
                       if getattr(decision, "categorie_origine", "") else {}),
                    **({"explication_ia": decision.explication_ia}
                       if getattr(decision, "explication_ia", "") else {}),
                }
            try:
                await self.bot.db.add_event(
                    case_id,
                    EventType.EVIDENCE.value,
                    author_type=AuthorType.SYSTEM.value,
                    content=evidence,
                    payload={
                        "source": "automod",
                        **where,
                        "extrait": extrait,
                        "raison": decision.raison,
                        "explication": decision.explication,
                        "citation": decision.citation,
                        "cible": decision.cible,
                        "signal_source": decision.signal_source,
                        "categorie": decision.categorie,
                        "categorie_label": categorie_label,
                        "gravite": decision.gravite,
                        "score_detecteur": round(decision.score_detecteur, 4),
                        "confiance": decision.confiance,
                        "actions": list(recorded or decision.actions),
                        "actions_prevues": list(decision.actions),
                        # Automod images: where the judged text came from and
                        # the image facts (hash, SafeSearch, scam anchors).
                        "origine": (profile or {}).get("origine")
                        or getattr(decision, "origine", "texte"),
                        **({"image": dataclasses.asdict(decision.image)}
                           if getattr(decision, "image", None) is not None else {}),
                        # Deterministic barème breakdown (session 2): the cran and
                        # every component that produced it, so the timeline can
                        # explain the sanction line by line.
                        **({
                            "cran": bareme.cran,
                            "points_recidive": round(bareme.points_recidive, 2),
                            "bareme": [
                                {"code": c.code, "delta": c.delta,
                                 "detail": label_in_text(
                                     c.detail, self.guild_locale(guild),
                                     self.infractions_perso)}
                                for c in bareme.composantes
                            ],
                        } if bareme is not None else {}),
                    },
                )
            except Exception as e:
                logger.error("automod: failed to attach evidence to case %s: %s", case_ref, e)

        return case_ref, case_id, primary_action, primary_sanction_id, recorded

    def guild_locale(self, guild: Optional[discord.Guild]) -> str:
        """The locale automod speaks in this guild.

        There is no automod-specific language any more: sanction DMs, alert
        cards and the AI-written reason all follow the server language set in
        ``/config`` -> Server settings (``utils/guild_language.py``). This is a
        sync hot path (one call per moderated message), so it reads the cached
        setting — see ``guild_locale_cached``.
        """
        from utils.guild_language import guild_locale_cached
        return guild_locale_cached(self.bot, guild)

    # Backwards-compatible alias used by the DM/notification helpers.
    def _dm_locale(self, guild: Optional[discord.Guild]) -> str:
        return self.guild_locale(guild)

    def response_language(self, guild: Optional[discord.Guild]) -> str:
        """Language name the AI writes its reason/explanation in."""
        from automod.nano import response_language_name
        return response_language_name(self.guild_locale(guild))

    async def _send_sanction_dm(self, member: discord.Member, case_id, case_ref: str,
                                primary_action: str, primary_sanction_id, decision: Decision,
                                message: Optional[discord.Message] = None, *,
                                explication: Optional[str] = None,
                                snapshot: Optional[Dict[str, Any]] = None):
        """DM the member their sanction with Server / Moddy-team appeal buttons."""
        if not primary_sanction_id:
            return  # cannot offer an appeal without a sanction to target
        from utils.appeal_views import build_sanction_dm_view
        guild = member.guild
        locale = self.guild_locale(guild)
        # A profile sanction quotes the judged name (an avatar has no text proof).
        snap = snapshot if (message is None and snapshot) else None
        content = (snap.get("content") if snap else self._judged_text(message, decision))
        view, files = build_sanction_dm_view(
            locale=locale,
            guild_name=guild.name if guild else "",
            guild_id=guild.id if guild else None,
            case_ref=case_ref or "—",
            action=primary_action,
            reason=decision.raison,
            explication=explication if explication is not None else decision.explication,
            case_id=str(case_id),
            sanction_id=str(primary_sanction_id),
            expires_at=self._expiry_for(decision, primary_action),
            proof_text=content or None,
            proof_author=(getattr(message.author, "display_name", None) if message
                          else (snap or {}).get("author_name")),
            proof_message_id=(str(message.id) if message
                              else ((snap or {}).get("message_id"))),
            proof_ts=(int(message.created_at.timestamp()) if message
                      else (snap or {}).get("ts")),
        )
        try:
            # Through the notification system: the sanction is worded by Moddy
            # (the appeal buttons are the way to contest it), so the DM is
            # attributed to the automod service + the server, flag greyed out.
            from notifications.models import NotificationContent, NotificationSource
            from utils.emojis import get_sanction_dm_emoji, get_sanction_accent
            await self.bot.notifications.send_dm(
                member,
                content=NotificationContent(
                    title=t(f"modules.automod_ai.dm.title_{primary_action}",
                            locale=locale),
                    body="{reason}",
                    icon=get_sanction_dm_emoji(primary_action),
                    accent_color=get_sanction_accent(primary_action),
                    sections=[{"title": "{explication_title}", "body": "{explication}"}],
                    footer="{case_ref}",
                    template_id=f"automod_ai.sanction.{primary_action}",
                ),
                source=NotificationSource.service_guild(
                    "automod_ai", guild.id if guild else 0),
                variables={
                    "reason": decision.raison or "",
                    "explication_title": t("modules.automod_ai.dm.explanation",
                                           locale=locale),
                    "explication": (explication if explication is not None
                                    else decision.explication) or "",
                    "case_ref": case_ref or "—",
                },
                view=view,
                files=files,
                locale=locale,
                # build_sanction_dm_view already ends with its own `sent_by`.
                attribution=False,
            )
        except (discord.Forbidden, discord.HTTPException):
            pass  # closed DMs — the case + channel notification still stand

    async def _shadow_context(self, message: discord.Message, n: int = 8) -> List[str]:
        """A short snapshot of preceding messages, stored on the eval candidate."""
        out: List[str] = []
        try:
            async for prev in message.channel.history(limit=n, before=message):
                if not (prev.content or "").strip():
                    continue
                out.append(prev.content[:300])
        except (discord.Forbidden, discord.HTTPException):
            return []
        out.reverse()
        return out

    async def _notify_shadow(self, message: discord.Message, decision: Decision,
                             bareme: ab.ResultatBareme):
        """Shadow mode: record an eval candidate + post a SIMULATION card.

        Applies nothing (no delete/sanction/case/DM). The card carries persistent
        ✅/❌/⚠️ annotation buttons that write a moderator's ruling back onto the
        candidate — the annotation flow that feeds the golden set (session 3) and,
        later, per-server precedents (session 7).
        """
        if not self.notify_channel_id:
            return
        guild = message.guild
        channel = guild.get_channel(int(self.notify_channel_id)) if guild else None
        if not channel or not isinstance(channel, discord.TextChannel):
            return
        me = guild.me
        if not channel.permissions_for(me).send_messages:
            return

        locale = self.guild_locale(guild)
        verdict_payload = {
            "sanctionnable": True,
            "categorie": decision.categorie,
            "categorie_label": infraction_label(
                decision.categorie, locale, self.infractions_perso),
            "gravite": decision.gravite,
            "confiance": decision.confiance,
            "citation": decision.citation,
            "cible": decision.cible,
            "raison": decision.raison,
            "explication": decision.explication,
            "signal_source": decision.signal_source,
            "score": round(decision.score_detecteur, 4),
            "actions": list(decision.actions),
            "locale": locale,
        }
        # Automod images: the (spoilered) image rides with the card, and the
        # stored payload remembers it so a re-render after an annotation click
        # keeps pointing at the same attachment.
        image_file = self._image_file(decision)
        if image_file is not None:
            verdict_payload["image_phash"] = decision.image.phash
            verdict_payload["image_attached"] = True
        bareme_payload = {
            "cran": bareme.cran,
            "duree_heures": bareme.duree_heures,
            "duree_secondes": bareme.duree_secondes,
            "require_approval": bareme.require_approval,
            "needs_review": bareme.needs_review,
            "actions": list(bareme.actions),
            "points_recidive": round(bareme.points_recidive, 2),
            "composantes": [
                {"code": c.code, "delta": c.delta,
                 "detail": label_in_text(c.detail, locale, self.infractions_perso)}
                for c in bareme.composantes
            ],
        }
        contexte = await self._shadow_context(message)

        candidate_id = None
        if getattr(self.bot, "db", None):
            candidate_id = await self.bot.db.create_eval_candidate(
                guild_id=self.guild_id,
                source="shadow_button",
                contenu=self._judged_text(message, decision),
                contexte=contexte,
                verdict=verdict_payload,
                cran=bareme.cran,
                bareme=bareme_payload,
                channel_id=message.channel.id,
                message_id=message.id,
                author_id=int(decision.auteur_id),
            )

        from utils.automod_shadow_views import render_shadow_card
        candidate = {
            "id": candidate_id,
            "guild_id": self.guild_id,
            "channel_id": message.channel.id,
            "message_id": message.id,
            "author_id": int(decision.auteur_id),
            "contenu": self._judged_text(message, decision),
            "contexte": contexte,
            "verdict": verdict_payload,
            "cran": bareme.cran,
            "bareme": bareme_payload,
            "verdict_humain": None,
            "annotated_by": None,
        }
        await self._send_alert(channel, render_shadow_card, candidate, image_file)

    async def _notify_budget_reduced(self, guild: Optional[discord.Guild]):
        """Post a one-off 'AI budget reached — reduced sensitivity' card.

        Fired at most once per guild per UTC day (the engine gates it): past the
        daily nano soft cap the funnel keeps deleting flagrant cases but stops
        spending AI calls on borderline ones. Purely informational.
        """
        if not self.notify_channel_id or guild is None:
            return
        channel = guild.get_channel(int(self.notify_channel_id))
        if not channel or not isinstance(channel, discord.TextChannel):
            return
        me = guild.me
        if not me or not channel.permissions_for(me).send_messages:
            return

        from discord import ui
        from utils.emojis import SHIELD
        from config import COLORS

        locale = self.guild_locale(guild)
        view = ui.LayoutView(timeout=None)
        container = ui.Container(accent_colour=discord.Colour(COLORS["warning"]))
        container.add_item(ui.TextDisplay(
            f"### {SHIELD} {t('modules.automod_ai.budget.title', locale=locale)}"))
        container.add_item(ui.TextDisplay(
            t("modules.automod_ai.budget.body", locale=locale,
              cap=ac.NANO_DAILY_SOFT_CAP)))
        view.add_item(container)
        try:
            await channel.send(view=view)
        except (discord.Forbidden, discord.HTTPException):
            return

    @staticmethod
    def _drop_image_gallery(view):
        """The same card without its MediaGallery items (image fallback)."""
        from discord import ui
        for container in list(view.children):
            for child in list(getattr(container, "children", [])):
                if isinstance(child, ui.MediaGallery):
                    container.remove_item(child)
        return view

    async def _send_alert(self, channel, render, candidate: dict, image_file) -> None:
        """Send a shadow card, with the image when possible, else without it."""
        if image_file is not None:
            try:
                await channel.send(view=render(candidate), files=[image_file])
                return
            except discord.Forbidden:
                # No "Attach Files": fall through and send the card bare —
                # and remember it, so annotation re-renders don't reference
                # an attachment the message never got.
                candidate["verdict"] = dict(candidate.get("verdict") or {},
                                            image_attached=False)
                db = getattr(self.bot, "db", None)
                if db is not None and candidate.get("id"):
                    try:
                        await db.set_eval_candidate_verdict_field(
                            candidate["id"], "image_attached", False)
                    except Exception as e:  # noqa: BLE001
                        logger.debug("automod: shadow image flag update failed: %s", e)
            except discord.HTTPException:
                return
        try:
            await channel.send(view=render(candidate))
        except (discord.Forbidden, discord.HTTPException):
            return

    def _image_file(self, decision: Decision) -> Optional[discord.File]:
        """A spoilered copy of the image behind an image decision (or None)."""
        image = getattr(decision, "image", None)
        svc = getattr(self.bot, "automod_images", None)
        if image is None or svc is None or not image.phash:
            return None
        img = svc.cached_by_phash(image.phash)
        if img is None:
            return None
        import io
        return discord.File(io.BytesIO(img.data), filename=f"image_{image.phash}.jpg",
                            spoiler=True)

    def _alert_channel(self, guild) -> Optional[discord.TextChannel]:
        """The mandatory alert channel if Moddy can post in it, else None."""
        if not self.notify_channel_id or guild is None:
            return None
        channel = guild.get_channel(int(self.notify_channel_id))
        if not channel or not isinstance(channel, discord.TextChannel):
            return None
        me = guild.me
        if me is None or not channel.permissions_for(me).send_messages:
            return None
        return channel

    def _card_files(self, decision: Decision, snapshot: Dict[str, Any], message_id):
        """The attachments that ride with an alert card: ``(files, names)``.

        A long message is attached as a ``.txt`` instead of being truncated, an
        image decision carries its (spoilered) image. ``names`` remembers what
        was attached so a later edit re-renders the very same view.
        """
        from utils.automod_render import is_long, make_text_file
        files: List[discord.File] = []
        names: Dict[str, Any] = {}
        content = snapshot.get("content") or ""
        if content and is_long(content):
            fname = f"message_{message_id}.txt"
            files.append(make_text_file(content, fname))
            names["text_file"] = fname
        image_file = self._image_file(decision)
        if image_file is not None:
            files.append(image_file)
            names["image"] = image_file.filename
        return files, names

    async def _notify_channel(self, message: discord.Message, decision: Decision,
                              bareme: Optional[ab.ResultatBareme],
                              snapshot: Dict[str, Any],
                              outcome: approvals.IncidentOutcome):
        """Post what happened to the mandatory server alert channel.

        Returns the sent message (or None) so the caller can link it to the
        case. The card lists the actions that REALLY took effect and, briefly,
        those that failed and why (``utils/automod_approval_views.py``).
        """
        guild = message.guild
        channel = self._alert_channel(guild)
        if channel is None:
            return None
        files, names = self._card_files(decision, snapshot, message.id)
        view = self._approval_card(
            decision, bareme, snapshot, self.guild_locale(guild), status="done",
            attachments=names, outcome=outcome,
            deleted="supprimer" in outcome.applied)
        try:
            return await channel.send(view=view, files=files,
                                      allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            if "image" not in names:
                return None
            # No "Attach Files" in the alert channel: never lose the alert
            # itself — resend without the image.
            files = [f for f in files if f.filename != names["image"]]
            view = self._drop_image_gallery(view)
            try:
                return await channel.send(view=view, files=files,
                                          allowed_mentions=discord.AllowedMentions.none())
            except (discord.Forbidden, discord.HTTPException):
                return None
        except discord.HTTPException:
            return None

    # ======================================================================
    # Member profiles (avatar / banner / names) — feature "profile"
    # ======================================================================
    #
    # Not run from ``on_message``: the events of ``cogs/module_events.py`` call
    # ``on_member_join`` / ``on_member_update`` / ``on_user_update``, which hand
    # the member to ``screen_member`` as a bounded background task. The shared
    # caches, the SafeSearch budget and the name verdicts live in
    # ``bot.automod_profiles`` (``services/automod_profile_service.py``); this
    # module only applies the server's policy. See docs/features/AUTOMOD.md "Profiles".

    _PROFILE_SCOPE_ALL = frozenset({"avatar", "banner", "pseudo"})

    @property
    def profile(self) -> Optional["ProfileFeature"]:
        feature = self._features.get("profile")
        return feature if isinstance(feature, ProfileFeature) else None

    def profile_active(self) -> bool:
        feature = self.profile
        return bool(self.enabled and feature is not None and feature.enabled)

    def _profile_service(self):
        return getattr(self.bot, "automod_profiles", None)

    def _member_lock(self, user_id: int) -> asyncio.Lock:
        locks = self.__dict__.setdefault("_profile_locks", {})
        lock = locks.get(user_id)
        if lock is None:
            lock = locks[user_id] = asyncio.Lock()
        return lock

    def _release_member_lock(self, user_id: int) -> None:
        locks = self.__dict__.get("_profile_locks", {})
        lock = locks.get(user_id)
        # Never drop a lock somebody is still queued on (two screenings of the
        # same member would then run concurrently on different lock objects).
        if lock is not None and not lock.locked() and not getattr(lock, "_waiters", None):
            locks.pop(user_id, None)

    def _spawn_screen(self, member: discord.Member, reason: str, scope) -> None:
        coro = self.screen_member(member, reason=reason, scope=frozenset(scope))
        svc = self._profile_service()
        if svc is not None:
            svc.spawn(coro, label=f"screen:{self.guild_id}:{member.id}")
            return
        spawn(coro, name=f"automod-screen:{self.guild_id}:{member.id}")

    # -- Events (called by ModuleEvents) -----------------------------------

    async def on_member_join(self, member: discord.Member):
        """A member joined: screen the whole profile in the background."""
        if not self.profile_active():
            return
        self._spawn_screen(member, "join", self._PROFILE_SCOPE_ALL)

    async def on_member_update(self, before: discord.Member, after: discord.Member):
        """Nickname or server avatar changed. The banner rides along (throttled)."""
        if not self.profile_active():
            return
        scope = set()
        if before.nick != after.nick:
            scope.add("pseudo")
        if before.guild_avatar != after.guild_avatar:
            scope.add("avatar")
        if scope:
            scope.add("banner")
            self._spawn_screen(after, "update", scope)

    async def on_user_update(self, before: discord.User, after: discord.User,
                             member: discord.Member):
        """Account name / display name / avatar changed (``member`` = this guild's)."""
        if not self.profile_active() or member is None:
            return
        scope = set()
        if before.name != after.name or before.global_name != after.global_name:
            scope.add("pseudo")
        if before.avatar != after.avatar:
            scope.add("avatar")
        if scope:
            scope.add("banner")
            self._spawn_screen(member, "update", scope)

    # -- Gates ----------------------------------------------------------------

    def _profile_exempt(self, member: discord.Member) -> bool:
        """Bots, the owner and anyone Moddy cannot outrank (never moderated),
        exempt roles, moderators."""
        if member.bot or self._is_protected(member):
            return True
        feature = self.profile
        exempt_roles = set(feature.config.get("exempt_roles", [])) if feature else set()
        if exempt_roles and any(r.id in exempt_roles for r in getattr(member, "roles", [])):
            return True
        if self.ignore_moderators and member.guild_permissions.manage_messages:
            return True
        return False

    def _profile_tier(self, member: discord.Member) -> str:
        """Priority tier of the SafeSearch budget: new accounts and fresh joins first."""
        now = datetime.now(timezone.utc)
        created = getattr(member, "created_at", None)
        joined = getattr(member, "joined_at", None)
        acct = (now - created).total_seconds() / 86400.0 if created else None
        tenure = (now - joined).total_seconds() / 86400.0 if joined else None
        return aip.nsfw_tier(acct, tenure, None)

    def profile_action_for(self, categorie: str) -> Optional[str]:
        """The configured ``action_profil`` of a profile infraction (None = off)."""
        entry = (self.sanctions or {}).get(categorie)
        entry = entry if isinstance(entry, dict) else {}
        if entry.get("enabled") is False or categorie in self.categories_desactivees:
            return None
        typ = infractions.get(categorie)
        return entry.get("action_profil") or (typ.default_profile_action if typ else None)

    # -- Screening --------------------------------------------------------------

    async def screen_member(self, member: discord.Member, *, reason: str = "update",
                            scope=None) -> None:
        """Screen a member's avatar / banner / names and apply the server's policy.

        Serialized per member so a burst of profile events never sanctions the
        same thing twice. Never raises into the caller's event loop.
        """
        scope = frozenset(scope) if scope is not None else self._PROFILE_SCOPE_ALL
        if not self.profile_active() or member is None:
            return
        try:
            async with self._member_lock(member.id):
                try:
                    if await global_sanctions.is_limited(self.bot, guild_id=self.guild_id):
                        return
                    if self._profile_exempt(member):
                        await self._lift_exempt_holds(member)
                        return
                    feature = self.profile
                    if "avatar" in scope and feature.avatar:
                        await self._screen_image(member, "avatar", reason)
                    if "banner" in scope and feature.banner:
                        await self._screen_image(member, "banner", reason)
                    if "pseudo" in scope and feature.pseudo:
                        await self._screen_names(member)
                except Exception as e:  # noqa: BLE001
                    logger.error("automod profile screening failed (guild %s, member %s): %s",
                                 self.guild_id, member.id, e, exc_info=True)
        finally:
            # After the lock is released (inside the block it is always held).
            self._release_member_lock(member.id)

    async def _lift_exempt_holds(self, member: discord.Member) -> None:
        """A member who became exempt (moderator, exempt role) is no longer held."""
        db = getattr(self.bot, "db", None)
        if db is None:
            return
        for hold in await db.list_member_profile_holds(self.guild_id, member.id):
            await self._lift_hold(member, hold, announce=False)

    async def _screen_image(self, member: discord.Member, kind: str, reason: str) -> None:
        svc = self._profile_service()
        db = getattr(self.bot, "db", None)
        if svc is None:
            return
        from services.automod_profile_service import BANNER_UNKNOWN
        hold = await db.get_profile_hold(self.guild_id, member.id, kind) if db else None

        if kind == "avatar":
            # Default avatar: nothing to look at. Guild avatar overrides global.
            has_custom = member.avatar is not None or member.guild_avatar is not None
            asset = member.display_avatar if has_custom else None
        else:
            asset = await svc.get_banner(member.id)
            if asset is BANNER_UNKNOWN:
                return      # fetch failed: neither flag nor lift anything on a guess

        if asset is None:
            if hold:
                await self._lift_hold(member, hold)   # the offending image is gone
            return

        check = await svc.check_asset(
            asset, kind=kind, guild_id=self.guild_id, tier=self._profile_tier(member))
        if not check.checked:
            # Budget refused / unreadable: nothing is sanctioned on a guess. An
            # existing hold on this very image is simply kept.
            if hold and hold.get("asset_key") == check.key:
                await self._enforce_hold(member, hold, check.key)
            return

        decision = self._image_profile_decision(member, check, kind)
        flagged = decision is not None and decision.sanctionnable
        if hold:
            if flagged:
                await self._enforce_hold(member, hold, check.key)
            else:
                await self._lift_hold(member, hold)
            return
        if decision is None:
            return
        if await svc.is_profile_allowed(self.guild_id, check.key):
            return          # an accepted appeal cleared this very asset
        # A simulation keeps its own marker: going live must not skip the member.
        done_subject = ("sim:" if self.dry_run else "") + check.key
        if await svc.already_done(self.guild_id, member.id, done_subject):
            return
        await svc.mark_done(self.guild_id, member.id, done_subject,
                            ac.PROFILE_DONE_TTL_ASSET_SECONDS)
        svc.stat("flagged" if flagged else "doubt")
        image = await svc.prepared_for_card(check, asset) if flagged or decision.doute else None
        await self.apply_profile_decision(
            member, decision, image_bytes=image.data if image else None,
            asset_url=check.url, kind=kind, asset_key=check.key)

    def _image_profile_decision(self, member: discord.Member, check, kind: str
                                ) -> Optional[Decision]:
        """SafeSearch / team-hash result -> a profile Decision (None = clean)."""
        locale = self.guild_locale(member.guild)
        meta = ImageMeta(
            phash=check.phash, dhash=check.dhash, filename=f"{kind}_{check.key}",
            safesearch=dict(check.likelihoods or {}), hash_match=check.hash_match)
        origine = ORIGINE_PROFIL_BANNIERE if kind == "banner" else ORIGINE_PROFIL_AVATAR
        from services.automod_profile_service import synthetic_id
        base = dict(
            message_id=synthetic_id(member.id, kind, check.key),
            auteur_id=str(member.id), actions=[], origine=origine, image=meta,
        )

        def build(axis: str, *, sanctionnable: bool, gravite: str, confiance: str,
                  source: str, score: float, decideur: str, level: str = "",
                  doute: Optional[str] = None) -> Decision:
            categorie = "profil_avatar_choquant" if axis == "gore" else "profil_avatar_nsfw"
            known = source == ac.SOURCE_IMAGE_HASH
            return Decision(
                sanctionnable=sanctionnable, categorie=categorie, gravite=gravite,
                raison=t(f"modules.automod_ai.profile.reason_{kind}_{axis}", locale=locale),
                explication=(
                    t("modules.automod_ai.image.explication_known", locale=locale) if known
                    else t(f"modules.automod_ai.image.explication_{'gore' if axis == 'gore' else 'nsfw'}",
                           locale=locale, level=level)),
                confiance=confiance, signal_source=source, score_detecteur=score,
                decideur=decideur, doute=doute, **base)

        if check.hash_verdict == "allow":
            return None
        if check.hash_verdict == "block":
            axis = "gore" if check.hash_kind == "gore" else "nsfw"
            return build(axis, sanctionnable=True, gravite="haute", confiance="high",
                         source=ac.SOURCE_IMAGE_HASH, score=1.0, decideur="equipe")

        likelihoods = check.likelihoods or {}
        nsfw = aip.safesearch_to_verdict(likelihoods, aip.AXIS_NSFW)
        gore = aip.safesearch_to_verdict(likelihoods, aip.AXIS_GORE)
        scores = {"VERY_LIKELY": 1.0, "LIKELY": 0.8, "POSSIBLE": 0.6}
        for axis, verdict, field in (("nsfw", nsfw, "adult"), ("gore", gore, "violence")):
            if verdict.sanctionnable:
                level = str(likelihoods.get(field, "UNKNOWN"))
                return build(axis, sanctionnable=True, gravite=verdict.gravite,
                             confiance=verdict.confiance, source=ac.SOURCE_SAFESEARCH,
                             score=scores.get(level, 0.4), decideur="safesearch",
                             level=level)
        for axis, verdict, field in (("nsfw", nsfw, "adult"), ("gore", gore, "violence")):
            if verdict.doute is not None:
                level = str(likelihoods.get(field, "UNKNOWN"))
                return build(axis, sanctionnable=False, gravite=verdict.gravite,
                             confiance=verdict.confiance, source=ac.SOURCE_SAFESEARCH,
                             score=scores.get(level, 0.4), decideur="safesearch",
                             level=level, doute=verdict.doute)
        return None

    async def _screen_names(self, member: discord.Member) -> None:
        """Judge nickname / display name / username (each distinct one once)."""
        svc = self._profile_service()
        if svc is None:
            return
        from services.automod_profile_service import name_subject, normalize_name
        guild = member.guild
        candidates: Dict[str, str] = {}
        for value in (member.nick, member.global_name, member.name):
            norm = normalize_name(value or "")
            if len(norm) >= 2 and norm not in candidates:
                candidates[norm] = value
        displayed = normalize_name(member.display_name)

        flagged = []
        for norm, value in candidates.items():
            judgement = await svc.judge_name(
                value, user_id=member.id, guild_id=self.guild_id, guild_name=guild.name,
                severity=self.severity,
                response_language=self.response_language(guild))
            d = judgement.decision
            if d is None:
                continue
            if d.sanctionnable:
                if await svc.is_profile_allowed(self.guild_id, name_subject(norm)):
                    continue        # an accepted appeal cleared this name
                flagged.append((norm != displayed, norm, d))
            elif d.doute and judgement.fresh:
                await self.apply_profile_decision(member, d, kind="pseudo")
        if not flagged:
            return
        flagged.sort(key=lambda item: item[0])      # the displayed name first
        not_displayed, norm, decision = flagged[0]

        subject = ("sim:" if self.dry_run else "") + name_subject(norm)
        if await svc.already_done(self.guild_id, member.id, subject):
            # Already sanctioned. If the member put the same name back where it
            # shows, the reset alone is repeated (no second warn).
            if (not not_displayed
                    and self.profile_action_for("profil_pseudo") == "rename_warn"):
                await self._rename_member(member, decision, None)
            return
        await svc.mark_done(self.guild_id, member.id, subject,
                            ac.PROFILE_DONE_TTL_PSEUDO_SECONDS)
        svc.stat("flagged")
        await self.apply_profile_decision(member, decision, kind="pseudo")

    # -- Holds ----------------------------------------------------------------

    async def _enforce_hold(self, member: discord.Member, hold: dict,
                            asset_key: Optional[str]) -> None:
        """The profile is still flagged: keep the member timed out.

        Re-applies the Discord timeout when it is gone (the member rejoined) or
        about to end, and follows the hold to a newer flagged asset. No new case.
        """
        db = getattr(self.bot, "db", None)
        guild = member.guild
        now = datetime.now(timezone.utc)
        until = getattr(member, "timed_out_until", None)
        renew = until is None or until - now < timedelta(
            hours=ac.PROFILE_HOLD_RENEW_WINDOW_HOURS)
        timeout_until = hold.get("timeout_until")
        if renew:
            me = guild.me
            if (me is not None and member != guild.owner and me.top_role > member.top_role
                    and me.guild_permissions.moderate_members
                    # Discord refuses a timeout on anyone holding Administrator.
                    and not getattr(getattr(member, "guild_permissions", None),
                                    "administrator", False)):
                locale = self.guild_locale(guild)
                duration = timedelta(hours=ac.PROFILE_HOLD_DURATION_HOURS)
                try:
                    self._mark_moddy_initiated(member.id, "mute")
                    await member.timeout(duration, reason=self._audit_reason(
                        None, now + duration,
                        t("modules.automod_ai.profile.case_reason_hold", locale=locale,
                          kind=t(f"modules.automod_ai.profile.kind.{hold['kind']}",
                                 locale=locale)))[:512])
                    timeout_until = now + duration
                    await self._extend_hold_sanction(hold, timeout_until)
                except (discord.Forbidden, discord.HTTPException):
                    pass
        if db is not None and (timeout_until != hold.get("timeout_until")
                               or (asset_key and asset_key != hold.get("asset_key"))):
            await db.upsert_profile_hold(
                self.guild_id, member.id, hold["kind"], categorie=hold.get("categorie"),
                asset_key=asset_key or hold.get("asset_key"), case_id=hold.get("case_id"),
                sanction_id=hold.get("sanction_id"), timeout_until=timeout_until)

    async def _extend_hold_sanction(self, hold: dict, until: datetime) -> None:
        """A renewed hold keeps its MUTE sanction alive.

        The case sanction was created with the first 28 d expiry and a renewal
        adds no new sanction: without this the expiration notifier would DM
        "your timeout is over" (and close the case) while the member is still
        held. Best effort.
        """
        db = getattr(self.bot, "db", None)
        if db is None or not hold.get("sanction_id"):
            return
        try:
            await db.extend_sanction_expiry(hold["sanction_id"], until)
        except Exception as e:  # noqa: BLE001
            logger.debug("automod: hold sanction extension failed: %s", e)

    async def _lift_hold(self, member: Optional[discord.Member], hold: dict, *,
                         announce: bool = True) -> None:
        """The profile is fixed (or no longer judged): free the member.

        Removes the timeout we put (never a longer one someone else set), revokes
        the case sanction, notes ``profil_corrige`` on the case timeline, deletes
        the hold and (``announce``) posts a short line in the alert channel.
        """
        db = getattr(self.bot, "db", None)
        guild = member.guild if member is not None else self.bot.get_guild(hold["guild_id"])
        kind = hold["kind"]
        lifted = False
        if member is not None:
            until = getattr(member, "timed_out_until", None)
            ours = hold.get("timeout_until")
            if until is not None and (ours is None or until <= ours + timedelta(minutes=5)):
                try:
                    locale = self.guild_locale(guild)
                    await member.timeout(None, reason=t(
                        "modules.automod_ai.profile.lift_reason", locale=locale)[:512])
                    lifted = True
                except (discord.Forbidden, discord.HTTPException):
                    pass
        if db is not None:
            if hold.get("sanction_id"):
                try:
                    await db.revoke_sanction(
                        hold["sanction_id"], IssuerType.AUTOMOD.value,
                        self.bot.user.id if self.bot.user else None)
                except Exception as e:  # noqa: BLE001
                    logger.debug("automod: hold sanction revoke failed: %s", e)
            if hold.get("case_id"):
                try:
                    await db.add_event(
                        hold["case_id"], EventType.COMMENT.value,
                        author_type=AuthorType.SYSTEM.value,
                        content="Profil corrigé : le membre a changé son "
                                f"{'avatar' if kind == 'avatar' else 'bandeau'}, "
                                "le timeout est levé.",
                        payload={"kind": "profil_corrige", "profile_kind": kind})
                except Exception as e:  # noqa: BLE001
                    logger.debug("automod: profil_corrige event failed: %s", e)
            await db.delete_profile_hold(self.guild_id, hold["user_id"], kind)
        svc = self._profile_service()
        if svc is not None:
            svc.stat("hold_lifted")
            if hold.get("asset_key"):
                # Putting the same image back must be judged again, not ignored.
                await svc.forget_done(self.guild_id, int(hold["user_id"]),
                                      hold["asset_key"])
        if announce and guild is not None:
            await self._notify_profile_fixed(guild, int(hold["user_id"]), kind)
        if lifted and guild is not None:
            await self._dm_profile_lifted(member, guild, kind)

    async def _dm_profile_lifted(self, member: discord.Member, guild: discord.Guild,
                                 kind: str) -> None:
        """Tell the member their timeout is over (they were told when it began).

        Through the notification system, attributed to the server. Best-effort:
        closed DMs or a notification outage never undo the lift.
        """
        notifications = getattr(self.bot, "notifications", None)
        if notifications is None:
            return
        from notifications.models import NotificationContent, NotificationSource
        from utils.emojis import MIC_OFF
        locale = self.guild_locale(guild)
        kind_label = t(f"modules.automod_ai.profile.kind.{kind}", locale=locale)
        try:
            await notifications.send_dm(
                member,
                content=NotificationContent(
                    title=t("modules.automod_ai.profile.lifted_dm_title", locale=locale),
                    body=t("modules.automod_ai.profile.lifted_dm_body", locale=locale,
                           kind="{kind}", server="{server}"),
                    icon=MIC_OFF,
                    template_id=f"automod.profile_lifted.{kind}",
                ),
                source=NotificationSource.service_guild("automod_ai", guild.id),
                variables={"kind": kind_label, "server": guild.name},
                locale=locale,
            )
        except Exception as e:  # noqa: BLE001 - the member is already free
            logger.debug("automod: profile lift DM failed for %s: %s", member.id, e)

    async def _notify_profile_fixed(self, guild: discord.Guild, user_id: int, kind: str):
        """A short "profile fixed" line in the mandatory alert channel."""
        channel = guild.get_channel(int(self.notify_channel_id)) \
            if self.notify_channel_id else None
        if not isinstance(channel, discord.TextChannel) or guild.me is None \
                or not channel.permissions_for(guild.me).send_messages:
            return
        from discord import ui
        from utils.emojis import DONE
        locale = self.guild_locale(guild)
        view = ui.LayoutView(timeout=None)
        container = ui.Container(accent_colour=discord.Colour(0x57F287))
        container.add_item(ui.TextDisplay(
            f"### {DONE} {t('modules.automod_ai.profile.fixed_title', locale=locale)}"))
        container.add_item(ui.TextDisplay(t(
            "modules.automod_ai.profile.fixed_body", locale=locale,
            user=f"<@{user_id}>", user_id=f"`{user_id}`",
            kind=t(f"modules.automod_ai.profile.kind.{kind}", locale=locale))))
        view.add_item(container)
        try:
            await channel.send(view=view, allowed_mentions=discord.AllowedMentions.none())
        except (discord.Forbidden, discord.HTTPException):
            return

    async def sweep_hold(self, hold: dict) -> str:
        """One hold of the periodic sweep (``cogs/automod_profiles.py``).

        Re-screens the member's current asset for this kind: still flagged ->
        the timeout is renewed, fixed -> lifted. Returns what happened.
        """
        db = getattr(self.bot, "db", None)
        guild = self.bot.get_guild(self.guild_id)
        feature = self.profile
        if guild is None or not self.profile_active() or feature is None \
                or not getattr(feature, hold["kind"], False):
            if db is not None:
                await db.delete_profile_hold(self.guild_id, hold["user_id"], hold["kind"])
            return "dropped"
        member = await get_or_fetch_member(guild, int(hold["user_id"]))
        if member is None:
            return "absent"   # re-timed out by the join screening if they come back
        await self.screen_member(member, reason="sweep", scope={hold["kind"]})
        return "checked"

    # -- Application ---------------------------------------------------------------

    def _profile_label(self, kind: str, locale: str) -> str:
        return t(f"modules.automod_ai.profile.kind.{kind}", locale=locale)

    async def _rename_member(self, member: discord.Member, decision: Decision,
                             case_ref: Optional[str]) -> str:
        """Reset the displayed name to the "Moderated name" placeholder.

        Returns ``"ok"``, ``"not_displayed"`` (the flagged name is not what shows
        on this server) or ``"failed"`` (permission / hierarchy / Discord error).
        """
        from services.automod_profile_service import normalize_name
        guild = member.guild
        if normalize_name(member.display_name) != normalize_name(
                getattr(decision, "contenu_juge", "") or ""):
            return "not_displayed"
        me = guild.me
        if (me is None or member == guild.owner or not me.guild_permissions.manage_nicknames
                or not me.top_role > member.top_role):
            return "failed"
        locale = self.guild_locale(guild)
        moderated = t("modules.automod_ai.profile.moderated_name", locale=locale)[:32]
        try:
            await member.edit(nick=moderated, reason=self._audit_reason(
                case_ref, None, decision.raison))
        except (discord.Forbidden, discord.HTTPException):
            return "failed"
        svc = self._profile_service()
        if svc is not None:
            svc.stat("renamed")
        return "ok"

    def _profile_plan(self, bareme: ab.ResultatBareme, decision: Decision):
        """The effective profile action and the case actions it produces.

        ``max_action`` is a hard ceiling: a ``hold`` (a timeout) under a "warn"
        ceiling degrades to a plain warn.
        """
        action = bareme.action_profil
        if action == "hold" and decision.categorie not in infractions.HOLD_TYPES:
            # A hold tracks an avatar / banner asset (and its table only knows
            # those kinds): a name configured with it falls back to its default.
            typ = infractions.get(decision.categorie)
            action = typ.default_profile_action if typ else "alert"
            if action == "hold":
                action = "alert"
        if action == "hold":
            if self.max_action == "warn":
                return "warn", ["warn"], 0
            return "hold", ["mute"], ac.PROFILE_HOLD_DURATION_HOURS
        if action == "rename_warn":
            return "rename_warn", ["warn"], 0
        if action == "bareme":
            actions = [a for a in bareme.actions if a != "supprimer"]
            return ("bareme" if actions else "alert"), actions, bareme.duree_heures or 0
        return "alert", [], 0

    async def apply_profile_decision(self, member: discord.Member, decision: Decision, *,
                                     image_bytes: Optional[bytes] = None,
                                     asset_url: Optional[str] = None,
                                     kind: str = "avatar",
                                     asset_key: Optional[str] = None) -> None:
        """Apply a profile decision (there is no message to delete or quote).

        Shares the barème, the heavy-sanction confirmation, the statistics, the
        simulation mode, the case, the Discord sanction, the alert card, the DM
        and the team labeling queue with :meth:`apply_decision`. What happens to
        the member is the server's ``action_profil`` for the infraction:

        * ``hold`` — timeout (28 d) until the avatar / banner is fixed;
        * ``rename_warn`` — reset the displayed name and warn;
        * ``alert`` — alert card only;
        * ``bareme`` — the cran ladder like a message (minus the deletion).
        """
        guild = member.guild
        locale = self.guild_locale(guild)
        if not decision.sanctionnable:
            # Unsure, nothing applied: the team still gets a copy.
            if getattr(decision, "doute", None):
                await self._enqueue_label(None, decision, motif="doute", member=member,
                                          image_bytes=image_bytes)
            return

        bareme = await self._compute_bareme(None, decision, member=member)
        if bareme.action_profil is None:
            return          # this infraction is switched off
        if bareme.action_profil == "bareme":
            bareme = await self._maybe_confirm_heavy(None, decision, bareme, member=member)
        action, actions, duree = self._profile_plan(bareme, decision)
        decision.actions = list(actions)
        decision.duree_heures = duree
        decision.duree_secondes = ((bareme.duree_secondes or 0) if action == "bareme"
                                   else duree * 3600)

        # Server-language wording (a cached verdict may have been written in
        # another language): the funnel's own explanation stays on the case.
        label = self._profile_label(kind, locale)
        if kind == "pseudo":
            decision.explication_ia = decision.explication
            decision.raison = t("modules.automod_ai.profile.reason_pseudo", locale=locale,
                                name=f"`{decision.contenu_juge}`")
            decision.explication = t("modules.automod_ai.profile.explication_pseudo",
                                     locale=locale)
        dm_explication = {
            "hold": t("modules.automod_ai.profile.dm_hold", locale=locale, kind=label),
            "rename_warn": t("modules.automod_ai.profile.dm_rename", locale=locale,
                             moderated=t("modules.automod_ai.profile.moderated_name",
                                         locale=locale)),
        }.get(action, decision.explication)

        self.count("decision")
        stats = getattr(self.bot, "stats", None)
        if stats is not None:
            stats.incr(
                "automod.decision", guild_id=self.guild_id,
                dims={"sanction": (actions[0] if actions else "alert"),
                      "dry_run": bool(self.dry_run)},
            )

        origine = {"avatar": ORIGINE_PROFIL_AVATAR, "banner": ORIGINE_PROFIL_BANNIERE,
                   "pseudo": ORIGINE_PROFIL_PSEUDO}[kind]
        profile = {
            "kind": kind, "origine": origine, "asset_key": asset_key,
            "asset_url": asset_url,
            "extrait": decision.contenu_juge if kind == "pseudo" else (asset_url or ""),
        }

        # Shadow mode: nothing applied, a SIMULATION card instead.
        if self.dry_run:
            await self._notify_profile(member, decision, [], None, None, bareme,
                                       action=action, kind=kind, image_bytes=image_bytes,
                                       simulation=True)
            await self._enqueue_label(None, decision, motif="simulation", bareme=bareme,
                                      member=member, image_bytes=image_bytes)
            return

        applied: List[str] = []
        notes: List[str] = []
        failed: Dict[str, str] = {}
        case_ref = case_id = primary_action = sanction_id = None

        # Apply FIRST and verify, THEN record the case (only what happened).
        timed_out = False
        if action in ("hold", "bareme"):
            discord_applied, failed = await self._apply_discord_sanction(
                guild, member, decision, None, actions)
            applied.extend(discord_applied)
            timed_out = "mute" in discord_applied
            if action == "hold" and not timed_out:
                notes.append("hold_failed")
        elif action == "rename_warn":
            outcome = await self._rename_member(member, decision, None)
            if outcome == "ok":
                applied.append("rename")
            else:
                notes.append("rename_failed" if outcome == "failed" else "not_displayed")

        if action != "alert":
            case_reason = decision.raison
            if action == "hold":
                case_reason = t("modules.automod_ai.profile.case_reason_hold",
                                locale=locale, kind=label)
            to_record = [a for a in applied if a in ("mute", "ban")]
            if "warn" in actions:
                to_record.append("warn")
            case_ref, case_id, primary_action, sanction_id, recorded = \
                await self._record_case(
                    None, decision, bareme, member=member, case_reason=case_reason,
                    profile=profile, applied=to_record)
            if "warn" in actions:
                if "warn" in recorded:
                    applied.append("warn")
                else:
                    failed["warn"] = act.FAIL_CASE
            if any(a in applied for a in ("mute", "ban")) \
                    and not any(a in recorded for a in ("mute", "ban")):
                failed["case"] = act.FAIL_CASE

        hold_stored = False
        if action == "hold" and timed_out and getattr(self.bot, "db", None):
            await self.bot.db.upsert_profile_hold(
                self.guild_id, member.id, kind, categorie=decision.categorie,
                asset_key=asset_key, case_id=case_id, sanction_id=sanction_id,
                timeout_until=datetime.now(timezone.utc)
                + timedelta(hours=ac.PROFILE_HOLD_DURATION_HOURS))
            hold_stored = True
            svc = self._profile_service()
            if svc is not None:
                svc.stat("hold")

        log_msg = await self._notify_profile(
            member, decision, applied, case_ref, primary_action, bareme, action=action,
            kind=kind, image_bytes=image_bytes, notes=notes, asset_url=asset_url,
            failed=failed)
        if log_msg is not None and case_id is not None:
            try:
                await self.bot.db.add_event(
                    case_id, EventType.EVIDENCE.value,
                    author_type=AuthorType.SYSTEM.value,
                    payload={"kind": "automod_log", "channel_id": log_msg.channel.id,
                             "message_id": log_msg.id},
                )
            except Exception as e:  # noqa: BLE001
                logger.debug("automod: could not store profile log ref: %s", e)

        # DM (through the notification system): only when a sanction was opened,
        # and a failed timeout is not announced as one.
        if (case_id is not None and primary_action is not None
                and not (action == "hold" and not timed_out)):
            await self._send_sanction_dm(
                member, case_id, case_ref, primary_action, sanction_id, decision, None,
                explication=dm_explication)

        await self._enqueue_label(
            None, decision, motif="sanction", bareme=bareme, case_id=case_id,
            applied=applied, member=member, image_bytes=image_bytes,
            hold_kind=kind if hold_stored else None)

    # -- Cards ------------------------------------------------------------------------

    def _profile_card(self, member: discord.Member, decision: Decision, applied: List[str],
                      case_ref: Optional[str], primary_action: Optional[str],
                      bareme: ab.ResultatBareme, *, action: str, kind: str,
                      image_bytes: Optional[bytes], notes: Optional[List[str]] = None,
                      simulation: bool = False, failed: Optional[Dict[str, str]] = None):
        """The profile alert / simulation card: ``(view, files, image_file)``."""
        import io
        from discord import ui
        from utils.emojis import SHIELD, get_sanction_accent
        from config import COLORS

        guild = member.guild
        locale = self.guild_locale(guild)
        accent = (get_sanction_accent(primary_action) if primary_action
                  else COLORS["warning"])

        def _label(a: str) -> str:
            if a == "rename":
                return t("modules.automod_ai.profile.action_rename", locale=locale)
            return t(f"modules.automod_ai.action.{a}", locale=locale)

        view = ui.LayoutView(timeout=None)
        container = ui.Container(accent_colour=discord.Colour(accent))
        title_key = "profile.title_sim" if simulation else "profile.title"
        container.add_item(ui.TextDisplay(
            f"### {SHIELD} {t(f'modules.automod_ai.{title_key}', locale=locale)}"))
        if simulation:
            container.add_item(ui.TextDisplay(
                f"-# {t('modules.automod_ai.shadow.badge', locale=locale)}"))
        actions_txt = ", ".join(_label(a) for a in applied) if applied \
            else t("modules.automod_ai.log.detection_only", locale=locale)
        body = (
            f"- **{t('modules.automod_ai.profile.member', locale=locale)} :** "
            f"<@{member.id}> (`{member.id}`)\n"
            f"- **{t('modules.automod_ai.profile.kind_label', locale=locale)} :** "
            f"{self._profile_label(kind, locale)}\n"
            f"- **{t('modules.automod_ai.profile.policy', locale=locale)} :** "
            f"{t(f'modules.automod_ai.profile.action.{action}', locale=locale)}\n"
            f"- **{t('modules.automod_ai.log.actions', locale=locale)} :** {actions_txt}\n"
            f"- **{t('modules.automod_ai.log.reason', locale=locale)} :** {decision.raison or '—'}"
        )
        if decision.explication:
            body += (f"\n- **{t('modules.automod_ai.log.explanation', locale=locale)} :** "
                     f"{decision.explication}")
        if case_ref:
            body += f"\n- **{t('modules.automod_ai.log.case', locale=locale)} :** `{case_ref}`"
        container.add_item(ui.TextDisplay(body))

        if action == "bareme" and bareme is not None and bareme.composantes:
            header = t("modules.automod_ai.bareme.title", locale=locale,
                       sanction=self._sanction_name(bareme, locale), cran=bareme.cran)
            container.add_item(ui.TextDisplay(
                f"**{header}**\n{self._bareme_breakdown(bareme, locale)}"))
        if failed:
            from utils.automod_render import failed_lines
            container.add_item(ui.TextDisplay(
                f"**{t('modules.automod_ai.log.not_applied', locale=locale)}**\n"
                f"{failed_lines(failed, locale)}"))
        for note in notes or []:
            container.add_item(ui.TextDisplay(
                f"-# {t(f'modules.automod_ai.profile.note_{note}', locale=locale)}"))
        if not simulation and action != "alert":
            container.add_item(ui.TextDisplay(
                f"-# {t('modules.automod_ai.log.appeal_hint', locale=locale)}"))
        view.add_item(container)

        # What was judged — spoilered: the name, or the (downscaled) image.
        files: List[discord.File] = []
        image_file = None
        quote = ui.Container(accent_colour=discord.Colour(accent), spoiler=True)
        if kind == "pseudo":
            quote.add_item(ui.TextDisplay(
                f"**{t('modules.automod_ai.profile.judged_name', locale=locale)}**\n"
                f"> {decision.contenu_juge or '*…*'}"))
        elif image_bytes:
            image_file = discord.File(io.BytesIO(image_bytes), filename=f"profile_{kind}.jpg",
                                      spoiler=True)
            files.append(image_file)
            quote.add_item(ui.MediaGallery(discord.MediaGalleryItem(
                f"attachment://{image_file.filename}", spoiler=True)))
        else:
            quote.add_item(ui.TextDisplay(
                f"-# {t('modules.automod_ai.profile.image_unavailable', locale=locale)}"))
        view.add_item(quote)
        return view, files, image_file

    async def _notify_profile(self, member: discord.Member, decision: Decision,
                              applied: List[str], case_ref: Optional[str],
                              primary_action: Optional[str], bareme: ab.ResultatBareme, *,
                              action: str, kind: str, image_bytes: Optional[bytes],
                              notes: Optional[List[str]] = None, simulation: bool = False,
                              asset_url: Optional[str] = None,
                              failed: Optional[Dict[str, str]] = None):
        """Post a profile alert (or simulation) card; returns the sent message."""
        guild = member.guild
        channel = guild.get_channel(int(self.notify_channel_id)) \
            if self.notify_channel_id else None
        if not isinstance(channel, discord.TextChannel) or guild.me is None \
                or not channel.permissions_for(guild.me).send_messages:
            return None
        view, files, image_file = self._profile_card(
            member, decision, applied, case_ref, primary_action, bareme, action=action,
            kind=kind, image_bytes=image_bytes, notes=notes, simulation=simulation,
            failed=failed)
        try:
            return await channel.send(view=view, files=files,
                                      allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            if image_file is None:
                return None
            # No "Attach Files": never lose the alert itself — resend without it.
            view = self._drop_image_gallery(view)
            try:
                return await channel.send(view=view,
                                          allowed_mentions=discord.AllowedMentions.none())
            except (discord.Forbidden, discord.HTTPException):
                return None
        except discord.HTTPException:
            return None
