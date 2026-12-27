"""
User command for Moddy
Display detailed information about a Discord user
"""

import discord
from utils.incognito import resolve_default_incognito
from utils.errors import NotYours
from discord import app_commands, ui
from cogs.error_handler import BaseView
from discord.ext import commands
from typing import Optional, Sequence, Collection
import aiohttp
import logging
from datetime import datetime
from config import COLORS, WEBSITE_URL
from utils.subscription import is_subscribed
from utils.staff_badges import ATTRIBUTE_ROLES, ROLE_BADGE_NAMES, role_badge
from utils.emojis import (
    EMOJIS, DISCORD_BADGES, MODDY_BADGES, AUTOMATIC_BADGES,
    MINI_VERIFIED, VERIFIED_BADGE, USER as USER_ICON, BANNER as BANNER_ICON, TEXT,
    VERIFIED_ORG, DOCS_VERIFIED_URL, WEB,
    get_user_verification_badge, format_verification_badge,
)
from utils.i18n import i18n
from utils.staff_flex import FlexSendButton, is_private_context, staff_roles
from moddy.app_commands import surfaces

HELP_CATEGORY = "lookup"

logger = logging.getLogger("moddy.cogs.user")


def _format_org_names(orgs: list, locale: str) -> str:
    """Format a list of org names into a readable string with locale-aware joining."""
    if not orgs:
        return ""
    bold = [f"**{o}**" for o in orgs]
    sep = " et " if locale == "fr" else " and "
    if len(bold) == 1:
        return bold[0]
    if len(bold) == 2:
        return f"{bold[0]}{sep}{bold[1]}"
    return ", ".join(bold[:-1]) + sep + bold[-1]


# Discord badge support article URLs (locale-specific)
DISCORD_BADGE_URLS = {
    "fr": "https://support.discord.com/hc/fr/articles/360035962891-Le-b-a-ba-des-Badges-de-Profil",
    "en-US": "https://support.discord.com/hc/en-us/articles/360035962891-Profile-Badges-101"
}


# (bit of `public_flags`, key of DISCORD_BADGES), in display order
DISCORD_FLAG_BADGES = (
    (0, "staff"),
    (1, "partner"),
    (18, "discord_mod"),          # Moderator Programs Alumni
    (2, "hypesquad"),
    (6, "hypesquad_bravery"),
    (7, "hypesquad_brilliance"),
    (8, "hypesquad_balance"),
    (3, "bug_hunter_level_1"),
    (14, "bug_hunter_level_2"),
    (22, "active_developer"),
    (17, "verified_bot_developer"),
    (9, "early_supporter"),
)


def _gap() -> ui.Separator:
    """Air between two groups, without a line."""
    return ui.Separator(visible=False, spacing=discord.SeparatorSpacing.small)


class UserInfoView(BaseView):
    """View for displaying user information using Components V2"""

    def __init__(self, user_data: dict, bot_data: Optional[dict], moddy_attributes: dict, locale: str, author_id: int, bot, user_verification_data: dict = None,
                 show_flex: bool = False, staff_role_names: Sequence[str] = (),
                 automatic_badges: Collection[str] = (),
                 team_page_url: Optional[str] = None):
        super().__init__(timeout=180)
        # Every role of staff_permissions, badge-only ones included.
        self.staff_role_names = staff_role_names
        #: Keys of MODDY_BADGES nobody gives by hand (AUTOMATIC_BADGES).
        self.automatic_badges = automatic_badges
        self.team_page_url = team_page_url
        # A staffer looking themselves up in a DM: offer the public flex card.
        self.show_flex = show_flex
        self.user_data = user_data
        self.bot_data = bot_data
        self.moddy_attributes = moddy_attributes
        self.locale = locale
        self.author_id = author_id
        self.bot = bot
        self.user_verification_data = user_verification_data or {}

        # Build the view
        self.build_view()

    def build_view(self):
        """Builds the Components V2 view with user information"""
        # Clear existing items
        self.clear_items()

        # Create main container
        container = ui.Container(accent_colour=COLORS["primary"])

        # Get user info
        user_id = self.user_data.get("id", "Unknown")
        username = self.user_data.get("username", "Unknown")
        discriminator = self.user_data.get("discriminator", "0")
        global_name = self.user_data.get("global_name", username)
        is_bot = self.user_data.get("bot", False)

        # Determine verification badge (3-tier system)
        verification_badge, org_names, tier = get_user_verification_badge(
            self.user_data, self.moddy_attributes, self.user_verification_data
        )
        badge_link = format_verification_badge(verification_badge)

        # Build title — badge is a hyperlink appended after the bold name
        title_name = username if is_bot else (self.user_data.get("global_name") or username)
        title = i18n.get(
            "commands.user.view.title",
            locale=self.locale,
            name=title_name,
            badge=badge_link
        )

        # Build avatar thumbnail URL
        avatar_hash = self.user_data.get("avatar")
        if avatar_hash:
            ext = "gif" if avatar_hash.startswith("a_") else "png"
            avatar_thumbnail_url = f"https://cdn.discordapp.com/avatars/{user_id}/{avatar_hash}.{ext}?size=256"
        else:
            default_index = (int(user_id) >> 22) % 6
            avatar_thumbnail_url = f"https://cdn.discordapp.com/embed/avatars/{default_index}.png"

        def row(key: str, value: str) -> str:
            return f"> **{i18n.get(f'commands.user.view.{key}', locale=self.locale)}:** {value}"

        # Who it is
        account = []

        # Display name (only for non-bots)
        if not is_bot:
            account.append(row("display_name", f"`{global_name}`"))

        tag = f"{username}#{discriminator}" if discriminator != "0" else f"@{username}"
        account.append(row("username", f"`{tag}`"))
        account.append(row("id", f"`{user_id}`"))

        # Account creation date
        try:
            timestamp = ((int(user_id) >> 22) + 1420070400000) // 1000
            account.append(row("created", f"<t:{timestamp}:D> (<t:{timestamp}:R>)"))
        except ValueError:
            pass

        # Account flags, only the ones that are true
        flags = self.user_data.get("flags", 0)
        for key, active in (
            ("bot", is_bot),
            ("spammer", bool(flags & (1 << 20))),
            ("provisional_account", bool(flags & (1 << 23))),
        ):
            if active:
                account.append(row(key, EMOJIS.get("done")))

        badges = []
        discord_badges = self._get_discord_badges()
        if discord_badges:
            badge_url = DISCORD_BADGE_URLS.get(self.locale, DISCORD_BADGE_URLS.get("en-US"))
            # No spaces between Discord badges
            badges.append(f"> **Discord:** [{''.join(discord_badges)}]({badge_url})")
        moddy_badges = self._get_moddy_badges()
        if moddy_badges:
            badges.append(f"> **Moddy:** {' '.join(moddy_badges)}")

        # How the profile looks
        profile = []
        banner_color = self.user_data.get("banner_color")
        if banner_color:
            profile.append(row("banner_color", f"`{banner_color}`"))
        clan_tag = (self.user_data.get("clan") or {}).get("tag")
        if clan_tag:
            profile.append(row("clan", f"`{clan_tag}`"))
        collectibles = self.user_data.get("collectibles")
        nameplate = collectibles.get("nameplate") if isinstance(collectibles, dict) else None
        for key, item in (("avatar_decoration", self.user_data.get("avatar_decoration_data")),
                          ("nameplate", nameplate)):
            sku_id = (item or {}).get("sku_id")
            if sku_id:
                profile.append(row(key, f"[`{sku_id}`](https://discord.com/shop#itemSkuId={sku_id})"))

        # The title and the account are one text beside the thumbnail; every
        # other group is its own text below, which spaces them evenly.
        container.add_item(ui.Section(
            ui.TextDisplay(f"{title}\n{self._group('account', account)}"),
            accessory=ui.Thumbnail(media=avatar_thumbnail_url)
        ))
        for key, lines in (("badges", badges), ("profile", profile)):
            if lines:
                container.add_item(ui.TextDisplay(self._group(key, lines)))

        # Add affiliation / verification notices
        notices = []
        show_learn_more = False

        if tier == "org_member":
            auto_orgs = [o for o in org_names if o in ("Discord", "Moddy Team")]
            custom_orgs = [o for o in org_names if o not in ("Discord", "Moddy Team")]

            for org in auto_orgs:
                if org == "Discord":
                    text = i18n.get("commands.user.view.discord_employee_notice", locale=self.locale)
                else:
                    text = i18n.get("commands.user.view.moddy_team_notice", locale=self.locale)
                notices.append(f"-# {MINI_VERIFIED} {text}")

            if custom_orgs:
                formatted = _format_org_names(custom_orgs, self.locale)
                text = i18n.get("commands.user.view.verified_org_member_notice", locale=self.locale, org_name=formatted)
                date_attr = self._get_badge_date("VERIFIED_ORG_MEMBER")
                if date_attr:
                    date_text = i18n.get("commands.user.view.verified_date", locale=self.locale, date=f"<t:{date_attr}:D>")
                    notices.append(f"-# {MINI_VERIFIED} {text} • {date_text}")
                else:
                    notices.append(f"-# {MINI_VERIFIED} {text}")
                show_learn_more = True
            elif not auto_orgs:
                # VERIFIED_ORG_MEMBER set but no org configured
                text = i18n.get("commands.user.view.verified_org_member_no_org_notice", locale=self.locale)
                date_attr = self._get_badge_date("VERIFIED_ORG_MEMBER")
                if date_attr:
                    date_text = i18n.get("commands.user.view.verified_date", locale=self.locale, date=f"<t:{date_attr}:D>")
                    notices.append(f"-# {MINI_VERIFIED} {text} • {date_text}")
                else:
                    notices.append(f"-# {MINI_VERIFIED} {text}")
                show_learn_more = True

        elif tier == "verified_org":
            text = i18n.get("commands.user.view.verified_org_notice", locale=self.locale)
            date_attr = self._get_badge_date("VERIFIED_ORG")
            if date_attr:
                date_text = i18n.get("commands.user.view.verified_date", locale=self.locale, date=f"<t:{date_attr}:D>")
                notices.append(f"-# {MINI_VERIFIED} {text} • {date_text}")
            else:
                notices.append(f"-# {MINI_VERIFIED} {text}")
            show_learn_more = True

        elif tier == "verified":
            date_attr = self._get_badge_date("VERIFIED")
            if date_attr:
                date_text = i18n.get("commands.user.view.verified_date", locale=self.locale, date=f"<t:{date_attr}:D>")
                notices.append(f"-# {MINI_VERIFIED} {date_text}")
            show_learn_more = True

        if show_learn_more:
            learn_more_text = i18n.get("commands.user.view.verified_learn_more", locale=self.locale)
            notices.append(f"-# [{learn_more_text}]({DOCS_VERIFIED_URL})")

        if notices:
            container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
            container.add_item(ui.TextDisplay("\n".join(notices)))

        # Add container to view
        self.add_item(container)

        # Add action buttons
        self._add_buttons()

    def _group(self, key: str, lines: list) -> str:
        """A titled block of quoted lines."""
        title = i18n.get(f"commands.user.sections.{key}", locale=self.locale)
        return "\n".join([f"**{title}**", *lines])

    def _get_badge_date(self, attr_key: str):
        """Return the verification date for a badge, checking data.verification first then legacy attributes."""
        date = (self.user_verification_data.get(attr_key) or {}).get("date")
        if date is not None:
            return str(date)
        return self.moddy_attributes.get(f"{attr_key}_DATE")

    def _get_discord_badges(self) -> list:
        """Get Discord badges for the user"""
        flags = self.user_data.get("public_flags", 0)
        badges = [DISCORD_BADGES[key] for bit, key in DISCORD_FLAG_BADGES if flags & (1 << bit)]

        # The API has no badge list, and `premium_type` is partner-only. A banner
        # or an animated avatar on a person's account needs Nitro.
        if not self.user_data.get("bot") and (
                self.user_data.get("banner")
                or str(self.user_data.get("avatar") or "").startswith("a_")):
            badges.append(DISCORD_BADGES["nitro"])

        # An app's "Supports Commands" badge: APPLICATION_COMMAND_BADGE.
        if (self.bot_data or {}).get("flags", 0) & (1 << 23):
            badges.append(DISCORD_BADGES["supports_commands"])

        return badges

    def _get_moddy_badges(self) -> list:
        """Get Moddy badges from the staff roles and the user attributes"""
        # Staff badges first, then the verification one, then the user badges.
        # The attributes cover the automatic dev team and older accounts.
        roles = set(self.staff_role_names) | {
            role for attr_name, role in ATTRIBUTE_ROLES.items()
            if self.moddy_attributes.get(attr_name)}
        badges = [role_badge(role) for role in ROLE_BADGE_NAMES if role in roles]

        # Discord staff, verified accounts (CERTIF: the older attribute) and the team
        is_discord_staff = bool(self.user_data.get("public_flags", 0) & (1 << 0))
        if is_discord_staff or any(
                self.moddy_attributes.get(name) for name in ("VERIFIED", "CERTIF", "TEAM")):
            badges.append(VERIFIED_BADGE)

        badges += [badge_emoji for attr_name, badge_emoji in MODDY_BADGES.items()
                   if (attr_name in self.automatic_badges if attr_name in AUTOMATIC_BADGES
                       else self.moddy_attributes.get(attr_name))]
        return [badge for badge in badges if badge]

    async def _get_server_info(self, guild_id: str) -> dict:
        """Try to get server information from Discord API using widget, preview, or invite"""
        result = {}

        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            # Try 1: Guild Widget (public, no auth needed)
            try:
                async with session.get(f"https://discord.com/api/v10/guilds/{guild_id}/widget.json") as resp:
                    if resp.status == 200:
                        widget_data = await resp.json()
                        result["name"] = widget_data.get("name")
                        if "instant_invite" in widget_data and widget_data["instant_invite"]:
                            # Extract invite code from full URL
                            invite_url = widget_data["instant_invite"]
                            if "discord.gg/" in invite_url:
                                result["invite_code"] = invite_url.split("discord.gg/")[-1]
                        return result
            except:
                pass

            # Try 2: Guild Preview (requires bot token, works for Discovery servers)
            try:
                headers = {
                    "Authorization": f"Bot {self.bot.http.token}",
                    "User-Agent": "DiscordBot (Moddy, 1.0)"
                }
                async with session.get(f"https://discord.com/api/v10/guilds/{guild_id}/preview", headers=headers) as resp:
                    if resp.status == 200:
                        preview_data = await resp.json()
                        result["name"] = preview_data.get("name")
                        return result
            except:
                pass

        return result

    def _add_buttons(self):
        """Add action buttons to the view"""
        button_row = ui.ActionRow()

        # Bot Info button (only if user is a bot)
        if self.bot_data:
            bot_info_btn = ui.Button(
                label=i18n.get("commands.user.buttons.bot_info", locale=self.locale),
                style=discord.ButtonStyle.primary,
                emoji="<:extension:1519792289625538713>",
                custom_id="bot_info"
            )
            bot_info_btn.callback = self.on_bot_info_click
            button_row.add_item(bot_info_btn)

        # Avatar button
        avatar_btn = ui.Button(
            label=i18n.get("commands.user.buttons.avatar", locale=self.locale),
            style=discord.ButtonStyle.secondary,
            emoji="<:face:1519793231699775578>",
            custom_id="avatar"
        )
        avatar_btn.callback = self.on_avatar_click
        button_row.add_item(avatar_btn)

        # Banner button
        if self.user_data.get("banner"):
            banner_btn = ui.Button(
                label=i18n.get("commands.user.buttons.banner", locale=self.locale),
                style=discord.ButtonStyle.secondary,
                emoji="<:banner:1519792732716007634>",
                custom_id="banner"
            )
            banner_btn.callback = self.on_banner_click
            button_row.add_item(banner_btn)

        # Description button (only if bot with description)
        if self.bot_data:
            description = self.bot_data.get("description", "")
            if description:
                desc_btn = ui.Button(
                    label=i18n.get("commands.user.buttons.description", locale=self.locale),
                    style=discord.ButtonStyle.secondary,
                    emoji="<:text:1519791921462120601>",
                    custom_id="description"
                )
                desc_btn.callback = self.on_description_click
                button_row.add_item(desc_btn)

            # Add bot button (only if user is a bot) - positioned at the right
            add_bot_btn = ui.Button(
                label=i18n.get("commands.user.buttons.add_bot", locale=self.locale),
                style=discord.ButtonStyle.link,
                url=f"https://discord.com/oauth2/authorize?client_id={self.user_data.get('id')}"
            )
            button_row.add_item(add_bot_btn)

        # Discord only takes a real address on a button (not a local one).
        if self.team_page_url and self.team_page_url.startswith("https://"):
            button_row.add_item(ui.Button(
                label=i18n.get("commands.user.buttons.team_page", locale=self.locale),
                style=discord.ButtonStyle.link,
                emoji=discord.PartialEmoji.from_str(WEB),
                url=self.team_page_url,
            ))

        if self.show_flex:
            # Persistent on its own (DynamicItem keyed by the staffer's id),
            # unlike the rest of this view.
            button_row.add_item(FlexSendButton(self.author_id, locale=self.locale))

        self.add_item(button_row)

    async def on_bot_info_click(self, interaction: discord.Interaction):
        """Handle Bot Info button click"""
        # Check if the user is the author
        if interaction.user.id != self.author_id:
            raise NotYours()

        # Create bot info view with Components V2
        bot_view = ui.LayoutView()
        bot_container = ui.Container(accent_colour=COLORS["primary"])

        def text(key: str, **kwargs) -> str:
            return i18n.get(f"commands.user.bot_info.{key}", locale=self.locale, **kwargs)

        def line(key: str, value: str) -> str:
            return f"> **{text(f'fields.{key}')}:** {value}"

        def yes_no(value) -> str:
            return EMOJIS.get("done") if value else EMOJIS.get("undone")

        bot_container.add_item(ui.TextDisplay(
            text("title", name=self.bot_data.get("name", "Unknown"))))

        identity = [line("id", f"`{self.user_data.get('id', 'Unknown')}`")]
        if "approximate_guild_count" in self.bot_data:
            identity.append(line("server_count", f"`{self.bot_data['approximate_guild_count']:,}`"))
        status = [line("public", yes_no(self.bot_data.get("bot_public"))),
                  line("verified", yes_no(self.bot_data.get("is_verified")))]
        links = []

        # Support server - try to get server info from Discord API
        guild_id = self.bot_data.get("guild_id")
        if guild_id:
            # Try to fetch guild widget or preview info
            server_info = await self._get_server_info(guild_id)
            server_name = server_info.get("name", "")
            invite_code = server_info.get("invite_code", "")
            if invite_code:
                url = f"https://discord.gg/{invite_code}"
                links.append(line("support_server", f"[{server_name}]({url})" if server_name else url))
            elif server_name:
                links.append(line("support_server", f"{server_name} (ID: `{guild_id}`)"))
            else:
                links.append(line("support_server_id", f"`{guild_id}`"))

        status.append(line("http_interactions", yes_no(self.bot_data.get("hook"))))
        # Global commands (check integration types)
        integration_config = self.bot_data.get("integration_types_config", {})
        status.append(line("global_commands", yes_no("1" in integration_config)))

        # Intents (based on flags)
        flags = self.bot_data.get("flags", 0)
        intents = [text(f"intents.{key}")
                   for bit, key in ((12, "presence"), (14, "guild_members"), (18, "message_content"))
                   if flags & (1 << bit)]
        if intents:
            identity.append(line("intents", f"`{', '.join(intents)}`"))

        for key, field in (("terms", "terms_of_service_url"), ("privacy", "privacy_policy_url")):
            if self.bot_data.get(field):
                links.append(line(key, self.bot_data[field]))

        tags = self.bot_data.get("tags", [])
        if tags:
            links.append(line("tags", ", ".join(f"`{tag}`" for tag in tags[:5])))

        for key, lines in (("account", identity), ("status", status), ("links", links)):
            if lines:
                bot_container.add_item(_gap())
                bot_container.add_item(ui.TextDisplay(self._group(key, lines)))

        bot_view.add_item(bot_container)

        await interaction.response.send_message(view=bot_view, ephemeral=True)

    async def on_description_click(self, interaction: discord.Interaction):
        """Handle Description button click"""
        # Check if the user is the author
        if interaction.user.id != self.author_id:
            raise NotYours()

        # Get bot description
        description = self.bot_data.get("description", "")
        if not description:
            await interaction.response.send_message(
                i18n.get("commands.user.errors.no_description", locale=self.locale),
                ephemeral=True
            )
            return

        # Create description view
        desc_view = ui.LayoutView()
        desc_container = ui.Container(accent_colour=COLORS["primary"])
        title = i18n.get("commands.user.bot_info.fields.description", locale=self.locale)
        desc_container.add_item(ui.TextDisplay(f"### {TEXT} {title}"))
        desc_container.add_item(ui.TextDisplay(f"```{description}```"))
        desc_view.add_item(desc_container)

        await interaction.response.send_message(view=desc_view, ephemeral=True)

    async def on_avatar_click(self, interaction: discord.Interaction):
        """Handle Avatar button click"""
        # Check if the user is the author
        if interaction.user.id != self.author_id:
            raise NotYours()

        user_id = self.user_data.get("id")
        avatar_hash = self.user_data.get("avatar")

        if not avatar_hash:
            await interaction.response.send_message(
                i18n.get("commands.user.errors.no_avatar", locale=self.locale),
                ephemeral=True
            )
            return

        # Build avatar URL
        extension = "gif" if avatar_hash.startswith("a_") else "png"
        avatar_base = f"https://cdn.discordapp.com/avatars/{user_id}/{avatar_hash}.{extension}"
        avatar_url = f"{avatar_base}?size=1024"

        # Create Components V2 view with MediaGallery
        badge, _, _ = get_user_verification_badge(self.user_data, self.moddy_attributes, self.user_verification_data)
        badge_link = format_verification_badge(badge)
        display_name = self.user_data.get("global_name") or self.user_data.get("username", "Unknown")
        avatar_title = i18n.get(
            "commands.avatar.view.title",
            locale=self.locale,
            name=display_name,
            badge=badge_link
        )
        avatar_view = ui.LayoutView()
        avatar_container = ui.Container(
            ui.TextDisplay(avatar_title),
            ui.MediaGallery(
                discord.MediaGalleryItem(media=avatar_url)
            ),
            ui.TextDisplay(f"**{i18n.get('commands.banner.view.download', locale=self.locale)}** [256]({avatar_base}?size=256) • [512]({avatar_base}?size=512) • [1024]({avatar_base}?size=1024) • [2048]({avatar_base}?size=2048)"),
            accent_colour=COLORS["primary"],
        )

        avatar_view.add_item(avatar_container)
        await interaction.response.send_message(view=avatar_view, ephemeral=True)

    async def on_banner_click(self, interaction: discord.Interaction):
        """Handle Banner button click"""
        # Check if the user is the author
        if interaction.user.id != self.author_id:
            raise NotYours()

        user_id = self.user_data.get("id")
        banner_hash = self.user_data.get("banner")

        if not banner_hash:
            await interaction.response.send_message(
                i18n.get("commands.user.errors.no_banner", locale=self.locale),
                ephemeral=True
            )
            return

        # Build banner URL
        extension = "gif" if banner_hash.startswith("a_") else "png"
        banner_base = f"https://cdn.discordapp.com/banners/{user_id}/{banner_hash}.{extension}"
        banner_url = f"{banner_base}?size=1024"

        # Create Components V2 view with MediaGallery
        badge, _, _ = get_user_verification_badge(self.user_data, self.moddy_attributes, self.user_verification_data)
        badge_link = format_verification_badge(badge)
        display_name = self.user_data.get("global_name") or self.user_data.get("username", "Unknown")
        banner_title_text = i18n.get(
            "commands.banner.view.title",
            locale=self.locale,
            name=display_name,
            badge=badge_link
        )
        banner_view = ui.LayoutView()
        banner_container = ui.Container(
            ui.TextDisplay(f"### {BANNER_ICON} {banner_title_text}"),
            ui.MediaGallery(
                discord.MediaGalleryItem(media=banner_url)
            ),
            ui.TextDisplay(f"**{i18n.get('commands.banner.view.download', locale=self.locale)}** [256]({banner_base}?size=256) • [512]({banner_base}?size=512) • [1024]({banner_base}?size=1024) • [2048]({banner_base}?size=2048)"),
            accent_colour=COLORS["primary"],
        )

        banner_view.add_item(banner_container)
        await interaction.response.send_message(view=banner_view, ephemeral=True)


class User(commands.Cog):
    """User information command"""

    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(
        name="user",
        description="Display detailed information about a Discord user"
    )
    @surfaces(aliases=("userinfo", "ui"))
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.describe(
        user="The user to lookup",
        incognito="Make response visible only to you"
    )
    async def user_command(
        self,
        interaction: discord.Interaction,
        user: discord.User,
        incognito: Optional[bool] = None
    ):
        """Display user information"""

        # === BLOC INCOGNITO ===
        if incognito is None:
            ephemeral = await resolve_default_incognito(self.bot, interaction.user.id)
        else:
            ephemeral = incognito

        # Get locale
        locale = i18n.get_user_locale(interaction)

        user_id = str(user.id)

        # Send loading message
        loading_msg = i18n.get("commands.user.loading", locale=locale)
        await interaction.response.send_message(loading_msg, ephemeral=ephemeral)

        # Fetch user data from Discord API
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            headers = {
                "Authorization": f"Bot {self.bot.http.token}",
                "User-Agent": "DiscordBot (Moddy, 1.0)"
            }

            # Get user data
            async with session.get(f"https://discord.com/api/v10/users/{user_id}", headers=headers) as resp:
                if resp.status != 200:
                    error_msg = i18n.get("commands.user.errors.not_found", locale=locale)
                    await interaction.edit_original_response(content=error_msg)
                    return

                user_data = await resp.json()

            # Check if user is a bot
            bot_data = None
            if user_data.get("bot"):
                # Get bot/application data
                async with session.get(f"https://discord.com/api/v10/applications/{user_id}/rpc", headers=headers) as resp:
                    if resp.status == 200:
                        bot_data = await resp.json()

        # Get Moddy attributes and verification data for the user
        moddy_attributes = {}
        user_verification_data = {}
        staff_role_names = []
        automatic = set()
        if self.bot.db:
            try:
                # find_user: a lookup must not add the person to the database.
                user_db_data = await self.bot.db.find_user(int(user_id))
                if user_db_data:
                    if not user_data.get("bot"):
                        automatic.add("USER")
                    moddy_attributes = user_db_data.get("attributes", {})
                    user_verification_data = (user_db_data.get("data") or {}).get("verification") or {}
            except Exception:
                logger.warning("User record lookup failed", exc_info=True,
                               extra={"user_id": user_id})
            try:
                if await is_subscribed(self.bot, int(user_id)):
                    automatic.add("PREMIUM")
            except Exception:
                logger.warning("Subscription lookup failed", exc_info=True,
                               extra={"user_id": user_id})
            try:
                permissions = await self.bot.db.get_staff_permissions(int(user_id))
                staff_role_names = permissions.get("roles") or []
            except Exception:
                logger.warning("Staff roles lookup failed", exc_info=True,
                               extra={"user_id": user_id})

        # Every staff member has a page: their chosen address, else their username.
        team_page_url = None
        if staff_role_names and not user_data.get("bot"):
            slug = None
            try:
                profile = await self.bot.db.get_staff_profile(int(user_id))
                slug = (profile or {}).get("slug")
            except Exception:
                logger.warning("Team page lookup failed", exc_info=True,
                               extra={"user_id": user_id})
            team_page_url = f"{WEBSITE_URL}/team/{slug or user_data.get('username')}"

        # Looking yourself up in a DM, as staff: add the Flex button. Its click
        # answers publicly, so the other side of the DM sees the proof.
        show_flex = (
            user.id == interaction.user.id
            and is_private_context(interaction)
            and bool(await staff_roles(interaction.user.id))
        )

        # Create the view
        view = UserInfoView(
            user_data=user_data,
            bot_data=bot_data,
            moddy_attributes=moddy_attributes,
            locale=locale,
            author_id=interaction.user.id,
            bot=self.bot,
            user_verification_data=user_verification_data,
            show_flex=show_flex,
            staff_role_names=staff_role_names,
            automatic_badges=automatic,
            team_page_url=team_page_url,
        )

        # Update the message with the view
        await interaction.edit_original_response(content=None, view=view)


async def setup(bot):
    await bot.add_cog(User(bot))
