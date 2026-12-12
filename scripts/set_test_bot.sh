#!/usr/bin/env bash
# Plug a TEST Discord bot into the Railway test environment of Moddy ("shades"),
# without anyone seeing its token: not Claude, not the terminal history, not a
# file, not `ps`.
#
#   bash scripts/set_test_bot.sh
#
# - Asks for the test server id (visible) and the bot token (hidden prompt).
# - Checks the token with Discord (GET /users/@me, token sent through curl's
#   stdin) and REFUSES the production bot (Moddy, 1373916203814490194).
# - Sets DISCORD_TOKEN (stdin) and SHADES_GUILD_IDS on the MODDY service of the
#   "shades" environment only, with --skip-deploys. Production is never touched.
# - Prints the invite link of the test bot (no Administrator permission).
#
# Needs: `railway login` done first.
set -euo pipefail
umask 077

PROJECT_ID="7d67c0f8-0ca6-4f75-985e-0d714e69f11c"   # Railway project "Moddy"
ENVIRONMENT="shades"                                # the test environment, never production
SERVICE="MODDY"
PROD_BOT_ID="1373916203814490194"
# view/send/history/reactions/emojis/embeds/files, manage messages/channels/roles/
# webhooks/nicknames, audit log, threads, kick/ban/timeout. No Administrator.
INVITE_PERMS="1478426488055"

die() { printf '\n✗ %s\n' "$1" >&2; exit 1; }

command -v railway >/dev/null || die "Railway CLI missing (brew install railway)."
railway whoami >/dev/null 2>&1 || die "Not logged in to Railway: run 'railway login' first."
[[ "$ENVIRONMENT" != "production" ]] || die "Refusing to write to production."

read -r -p "Test server id (right click on the server → Copy Server ID): " GUILD_ID
GUILD_ID="${GUILD_ID//[[:space:]]/}"
[[ "$GUILD_ID" =~ ^[0-9]{17,20}$ ]] || die "That is not a Discord server id (17-20 digits)."

read -r -s -p "Test bot token (hidden, paste then Enter): " BOT_TOKEN
echo
BOT_TOKEN="${BOT_TOKEN//[[:space:]]/}"
BOT_TOKEN="${BOT_TOKEN#Bot}"
trap 'BOT_TOKEN=""; unset BOT_TOKEN' EXIT
[[ -n "$BOT_TOKEN" ]] || die "Nothing was pasted. Nothing was sent."
(( ${#BOT_TOKEN} >= 50 && ${#BOT_TOKEN} <= 100 )) \
  || die "This does not look like a bot token (${#BOT_TOKEN} characters): Developer Portal → Bot → Reset Token. Nothing was sent."

printf 'Checking the token with Discord… '
me=$(printf 'Authorization: Bot %s\n' "$BOT_TOKEN" \
  | curl -sS --max-time 15 -H @- -w '\n%{http_code}' https://discord.com/api/v10/users/@me) \
  || die "Discord could not be reached. Nothing was sent."
status="${me##*$'\n'}"; body="${me%$'\n'*}"
[[ "$status" == "200" ]] || die "Discord refused the token (HTTP $status). Nothing was sent."
read -r BOT_ID BOT_NAME IS_BOT < <(printf '%s' "$body" | python3 -c \
  'import sys,json; d=json.load(sys.stdin); print(d["id"], d["username"], d.get("bot", False))')
[[ "$IS_BOT" == "True" ]] || die "This is a user token, not a bot token. Nothing was sent."
[[ "$BOT_ID" != "$PROD_BOT_ID" ]] || die "This is the PRODUCTION Moddy bot. Use a separate test application. Nothing was sent."
echo "valid: $BOT_NAME ($BOT_ID)."

printf 'Sending it to Railway (%s / %s, no redeploy)… ' "$SERVICE" "$ENVIRONMENT"
printf '%s' "$BOT_TOKEN" | railway variable set DISCORD_TOKEN --stdin --skip-deploys \
  -p "$PROJECT_ID" -e "$ENVIRONMENT" -s "$SERVICE" >/dev/null \
  || die "Railway refused the token (rights?). Nothing was stored."
railway variable set "SHADES_GUILD_IDS=$GUILD_ID" --skip-deploys \
  -p "$PROJECT_ID" -e "$ENVIRONMENT" -s "$SERVICE" >/dev/null \
  || die "Railway refused SHADES_GUILD_IDS."
echo "done."

echo
echo "✓ Test bot $BOT_NAME is set on Railway ($SERVICE, $ENVIRONMENT); Shades is allowed on server $GUILD_ID."
echo "  1. In the Developer Portal → Bot, turn ON the Message Content and Server Members intents."
echo "  2. Invite it to the test server:"
echo "     https://discord.com/oauth2/authorize?client_id=$BOT_ID&scope=bot+applications.commands&permissions=$INVITE_PERMS&guild_id=$GUILD_ID"
