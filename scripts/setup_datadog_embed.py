#!/usr/bin/env python3
"""datadog.moddy.app → Datadog secure embed, in one run (2026-12-12).

What it does, without ever printing or storing a secret:

1. asks (hidden input) for a Datadog API key and an Application key of the
   account that receives Moddy's data (the student account, US5);
2. finds the dashboard "Moddy — Shades (IA)" (or the id given with --dashboard);
3. deletes its public share links (anyone with the link could open it);
4. creates a **secure embed** (single-use signed URLs, see
   docs/infra/RAILWAY.md) and receives its base URL + credential;
5. pipes both into the Cloudflare Worker ``moddy-datadog-gate`` as secrets
   (``DATADOG_EMBED_URL``, ``DATADOG_EMBED_CREDENTIAL``) through
   ``npx wrangler secret put`` (stdin, never argv). If wrangler is not logged
   in, it opens ``wrangler login`` in the browser first.

Afterwards revoke the Application key you created for this (it is not kept).

Usage:  python3 scripts/setup_datadog_embed.py [--dashboard abc-def-ghi] [--site us5.datadoghq.com]
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

ACCOUNT_ID = "9ab1c0bd5bcf26c10b2b28448f7647ca"   # Cloudflare account holding moddy.app
WORKER = "moddy-datadog-gate"
TITLE = "Moddy — Shades (IA)"


def api(site: str, keys: dict, method: str, path: str, body=None):
    req = urllib.request.Request(
        f"https://api.{site}{path}", method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"DD-API-KEY": keys["api"], "DD-APPLICATION-KEY": keys["app"],
                 "Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        return exc.code, {"error": detail}


RAILWAY = ("-p", "7d67c0f8-0ca6-4f75-985e-0d714e69f11c", "-e", "shades", "-s", "MODDY")


def railway_api_key() -> str:
    """The test bot's DD_API_KEY (already accepted by the account that gets the data),
    read with the Railway CLI. Empty when unavailable."""
    for cwd in ("/tmp/rw-test", os.getcwd()):
        if not os.path.isdir(cwd):
            continue
        try:
            res = subprocess.run(["railway", "variables", *RAILWAY, "--json"], cwd=cwd,
                                 capture_output=True, text=True, timeout=60)
            if res.returncode == 0:
                return (json.loads(res.stdout).get("DD_API_KEY") or "").strip()
        except Exception:  # noqa: BLE001 - fall back to asking
            pass
    return ""


def die(msg: str) -> None:
    print(f"\n✗ {msg}")
    sys.exit(1)


def check_keys(site, keys) -> None:
    """Say which key is wrong, without ever showing either."""
    import re
    app = keys["app"]
    if re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", app.lower()):
        die("tu as collé l'ID de la clé d'application (format UUID), pas sa valeur. "
            "La valeur (40 caractères) n'est montrée qu'à la création : crée une nouvelle "
            "clé et copie la valeur affichée.")
    if not re.fullmatch(r"[0-9a-f]{40}", app.lower()):
        print(f"  ! la clé d'application ne ressemble pas à une clé Datadog "
              f"({len(app)} caractères, 40 hexadécimaux attendus) : on essaie quand même.")
    req = urllib.request.Request(f"https://api.{site}/api/v1/validate",
                                 headers={"DD-API-KEY": keys["api"]})
    try:
        with urllib.request.urlopen(req, timeout=30):
            pass
    except urllib.error.HTTPError as exc:
        die(f"la clé API est refusée sur {site} (HTTP {exc.code}).")
    status, _ = api(site, keys, "GET", "/api/v1/dashboard?count=1")
    if status == 401:
        die("la clé API est bonne mais la clé d'application est refusée : elle a sans doute été "
            "créée dans une autre organisation (vérifie en haut à gauche de Datadog que tu es "
            "bien sur le compte étudiant, pas « brunel »), ou elle a été révoquée.")
    print("✓ clés acceptées")


def find_dashboard(site, keys, wanted):
    status, data = api(site, keys, "GET", "/api/v1/dashboard")
    if status in (401, 403):
        die(f"Datadog refuse les clés (HTTP {status}). La clé d'application doit venir du même "
            "compte que la clé API (le compte étudiant, US5) ; une clé d'application se copie "
            "en entier juste après sa création.")
    if status != 200:
        die(f"liste des dashboards impossible (HTTP {status}) : {data.get('error', '')}")
    boards = data.get("dashboards", [])
    if wanted:
        if not any(b["id"] == wanted for b in boards):
            die(f"dashboard {wanted} introuvable dans ce compte")
        return wanted
    matches = [b for b in boards if b.get("title") == TITLE]
    if len(matches) != 1:
        titles = ", ".join(f"{b['id']} « {b.get('title')} »" for b in boards[:15]) or "aucun"
        die(f"{len(matches)} dashboard(s) nommé(s) « {TITLE} ». Relance avec --dashboard <id>. "
            f"Dashboards vus : {titles}")
    return matches[0]["id"]


def remove_public_shares(site, keys, dashboard_id):
    """Every share of this dashboard that is not a secure embed goes
    (open link, invite, basic embed): only signed URLs may open it."""
    status, data = api(site, keys, "GET", f"/api/v2/dashboard/{dashboard_id}/shared")
    if status == 404:
        return 0
    if status != 200:
        print(f"  ! partages illisibles (HTTP {status}) : supprime le lien public à la main "
              "(Share → Manage shared dashboards).")
        return 0
    removed = 0
    for share in data.get("data", []):
        attrs = share.get("attributes", {})
        if attrs.get("share_type") == "secure-embed" or not attrs.get("token"):
            continue
        st, _ = api(site, keys, "DELETE", f"/api/v1/dashboard/public/{attrs['token']}")
        if st in (200, 204):
            removed += 1
        else:
            print(f"  ! partage {attrs.get('share_type')} non supprimé (HTTP {st}) : "
                  "supprime-le à la main.")
    return removed


def create_secure_embed(site, keys, dashboard_id):
    body = {"data": {"type": "secure_embed_request", "attributes": {
        "status": "active", "title": TITLE, "global_time_selectable": True,
        "global_time": {"live_span": "1w"}, "selectable_template_vars": [],
        "viewing_preferences": {"high_density": False, "theme": "dark"}}}}
    status, data = api(site, keys, "POST",
                       f"/api/v2/dashboard/{dashboard_id}/shared/secure-embed", body)
    if status not in (200, 201):
        die(f"création de l'embed sécurisé refusée (HTTP {status}) : {data.get('error', '')}\n"
            "  Vérifie Organization Settings → Public Sharing → Settings : « Embed » activé.")
    attrs = data["data"]["attributes"]
    if not attrs.get("credential") or not attrs.get("url"):
        die("Datadog n'a pas renvoyé de credential : supprime l'embed créé et relance.")
    return attrs["url"], attrs["credential"]


def wrangler(*args, stdin: str | None = None, check=True):
    env = dict(os.environ, CLOUDFLARE_ACCOUNT_ID=ACCOUNT_ID)
    return subprocess.run(["npx", "-y", "wrangler@latest", *args], input=stdin, text=True,
                          env=env, check=check, capture_output=stdin is not None)


def cloudflare_logged_in() -> bool:
    # `wrangler whoami` exits 0 even when logged out: read what it says
    res = subprocess.run(["npx", "-y", "wrangler@latest", "whoami"], text=True,
                         capture_output=True, env=dict(os.environ, CLOUDFLARE_ACCOUNT_ID=ACCOUNT_ID))
    out = (res.stdout + res.stderr).lower()
    return res.returncode == 0 and "not authenticated" not in out


def put_secret(name: str, value: str) -> None:
    res = wrangler("secret", "put", name, "--name", WORKER, stdin=value, check=False)
    if res.returncode != 0:
        # never echo the input; wrangler's own message is safe to show
        die(f"wrangler n'a pas pu poser {name} : {(res.stderr or res.stdout)[-400:]}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dashboard", help="id du dashboard (sinon trouvé par son titre)")
    ap.add_argument("--site", default="us5.datadoghq.com")
    args = ap.parse_args()

    print("Compte Datadog ÉTUDIANT (celui qui reçoit les données de Moddy).")
    print("Déjà créé l'embed sécurisé dans Datadog (Share → Secure embed) ? "
          "Laisse la clé d'application vide et colle le Credential + la Base URL.")
    print(f"Clé d'application : https://app.{args.site}/organization-settings/application-keys")
    app_key = getpass.getpass("Clé d'application Datadog (saisie masquée, vide = embed déjà créé) : ").strip()
    if not app_key:
        credential = getpass.getpass("Credential de l'embed (saisie masquée) : ").strip()
        url = input("Base URL de l'embed : ").strip()
        if not credential or not url.startswith(f"https://p.{args.site.split('.', 1)[0]}."):
            die("credential vide ou Base URL inattendue (https://p.us5.datadoghq.com/…)")
        print("  (pense à supprimer l'ancien lien public dans Share → Public link → Unshare)")
    else:
        api_key = railway_api_key()
        if api_key:
            print("✓ clé API reprise du bot de test (Railway)")
        else:
            api_key = getpass.getpass("Clé API Datadog (saisie masquée) : ").strip()
        keys = {"api": api_key, "app": app_key}
        api_key = app_key = ""
        check_keys(args.site, keys)
        dashboard_id = find_dashboard(args.site, keys, args.dashboard)
        print(f"✓ dashboard {dashboard_id}")
        removed = remove_public_shares(args.site, keys, dashboard_id)
        print(f"✓ {removed} lien(s) public(s) supprimé(s)")
        url, credential = create_secure_embed(args.site, keys, dashboard_id)
        keys.clear()
        print("✓ embed sécurisé créé")

    if not cloudflare_logged_in():
        print("Connexion Cloudflare : une page s'ouvre dans le navigateur, accepte-la.")
        wrangler("login")
        if not cloudflare_logged_in():
            die("connexion Cloudflare échouée ; relance le script")
    put_secret("DATADOG_EMBED_URL", url)
    put_secret("DATADOG_EMBED_CREDENTIAL", credential)
    credential = ""
    print("✓ secrets posés sur le Worker moddy-datadog-gate")
    print("\nTerminé. Ouvre https://datadog.moddy.app, puis révoque la clé d'application "
          "créée pour ce script.")


if __name__ == "__main__":
    main()
