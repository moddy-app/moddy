#!/usr/bin/env bash
# Put the Datadog API key into the Moddy bot's Railway variables without anyone
# seeing it: not Claude, not the terminal history, not a file, not `ps`.
#
#   bash scripts/set_datadog_key.sh
#
# - The key is typed (or pasted) at a hidden prompt; it never appears on screen.
# - It is checked against Datadog US5 (/api/v1/validate) through curl's stdin,
#   never on a command line.
# - It is sent to Railway with `railway variable set DD_API_KEY --stdin`
#   (again stdin, never a command-line argument), with --skip-deploys: the
#   running bot is NOT redeployed; the key is used at the next deploy.
# - Nothing is written to disk; the shell variable is wiped at the end.
#
# Needs: `railway login` done first (the Railway CLI is installed).
set -euo pipefail
umask 077

PROJECT_ID="7d67c0f8-0ca6-4f75-985e-0d714e69f11c"   # Railway project "Moddy"
ENVIRONMENT="${RAILWAY_ENVIRONMENT_NAME:-production}"
VALIDATE_URL="https://api.us5.datadoghq.com/api/v1/validate"

die() { printf '\n✗ %s\n' "$1" >&2; exit 1; }

command -v railway >/dev/null || die "Railway CLI missing (brew install railway)."
railway whoami >/dev/null 2>&1 || die "Not logged in to Railway: run 'railway login' first."

echo "Services of the Moddy project ($ENVIRONMENT):"
railway service list -p "$PROJECT_ID" -e "$ENVIRONMENT" 2>/dev/null \
  || railway status -p "$PROJECT_ID" -e "$ENVIRONMENT" 2>/dev/null \
  || echo "  (could not list them; type the bot service name)"
echo
read -r -p "Bot service name: " SERVICE
[[ -n "$SERVICE" ]] || die "No service given."

# Hidden prompt: nothing is echoed, nothing goes to the history.
read -r -s -p "Datadog API key (hidden, paste then Enter): " DD_KEY
echo
DD_KEY="${DD_KEY//[[:space:]]/}"
trap 'DD_KEY=""; unset DD_KEY' EXIT
[[ -n "$DD_KEY" ]] || die "Nothing was pasted. Nothing was sent."
[[ "$DD_KEY" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}- ]] && die "This is the key's ID (a UUID), not the key itself: on the API Keys page, click the key and copy its value. Nothing was sent."
(( ${#DD_KEY} >= 20 && ${#DD_KEY} <= 200 )) || die "This does not look like a Datadog API key (${#DD_KEY} characters). Nothing was sent."
# Datadog itself decides below: an application key or an access token is refused there.

printf 'Checking the key with Datadog US5… '
status=$(printf 'DD-API-KEY: %s\n' "$DD_KEY" \
  | curl -sS -o /dev/null -w '%{http_code}' --max-time 15 -H @- "$VALIDATE_URL") \
  || die "Datadog could not be reached. Nothing was sent."
[[ "$status" == "200" ]] || die "Datadog refused the key (HTTP $status): check it is an API key (not an application key) of the US5 org (us5.datadoghq.com). Nothing was sent."
echo "valid."

printf 'Sending it to Railway (%s / %s, no redeploy)… ' "$SERVICE" "$ENVIRONMENT"
printf '%s' "$DD_KEY" | railway variable set DD_API_KEY --stdin --skip-deploys \
  -p "$PROJECT_ID" -e "$ENVIRONMENT" -s "$SERVICE" >/dev/null \
  || die "Railway refused the variable (service name? rights?). The key was not stored."
echo "done."

echo
echo "✓ DD_API_KEY is set on Railway ($SERVICE, $ENVIRONMENT). The running bot was not restarted."
echo "  Optional: in the Railway dashboard, seal the variable (⋮ → Seal) so nobody can read it back."
