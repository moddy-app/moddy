"""
Deterministic sanction scale (barème) — session 2.

nano **qualifies** a message (category + gravity + confidence); this module
**computes the sanction**. The result is 100 % reproducible, auditable and
explainable: given the same verdict, the same recidivism history and the same
guild config, the barème always returns the same *cran* (rung) on a single
sanction ladder, together with a line-by-line breakdown of how it got there.

The module is **pure**: no I/O, no Discord, no DB. The caller
(``modules/automod_ai.py``) gathers the inputs (the member's past sanctions, their
age on the server, the guild severity/config) and translates the returned cran
into Discord actions. This keeps the whole thing table-testable to a dry.

See docs/features/AUTOMOD.md §2bis and docs/archive/AUTOMOD_V2_PLAN.md (Session 2).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from . import actions as act
from . import infractions

# ---------------------------------------------------------------------------
# 1. The ladder — every sanction is one rung on a single scale
# ---------------------------------------------------------------------------
#
# ``supprimer`` is ALWAYS included: in the ``content`` feature the message is
# always the problem, so it always goes. A cran maps to the Discord actions the
# module applies and the timeout duration in hours (``None`` = no timed
# component, ``0`` = permanent for ban).

CRAN_MIN = 0
CRAN_MAX = 7

# cran -> (actions, duree_heures)
LADDER: Dict[int, Tuple[List[str], Optional[int]]] = {
    0: (["supprimer"], None),            # deletion only
    1: (["warn", "supprimer"], 0),       # warn
    2: (["mute", "supprimer"], 2),       # short mute
    3: (["mute", "supprimer"], 12),      # medium mute
    4: (["mute", "supprimer"], 48),      # long mute
    5: (["mute", "supprimer"], 168),     # very long mute (7 d)
    6: (["mute", "supprimer"], 672),     # maximal mute (28 d)
    7: (["ban", "supprimer"], 0),        # ban (permanent)
}


def ladder_for(cran: int) -> Tuple[List[str], Optional[int]]:
    """Return ``(actions, duree_heures)`` for a cran (clamped to 0..7)."""
    cran = max(CRAN_MIN, min(CRAN_MAX, int(cran)))
    actions, duree = LADDER[cran]
    return list(actions), duree


# ---------------------------------------------------------------------------
# 2. Floor cran per (category × gravity) — the "cold" first-offence policy
# ---------------------------------------------------------------------------

# Derived from the infraction catalogue (``core/automod/infractions.py``), the single
# source of truth. Only the 11 categories nano / SafeSearch can return live here;
# profile and custom (``perso:*``) types are resolved through ``infractions.get``.
PLANCHER: Dict[Tuple[str, str], int] = {
    (t.id, g): t.plancher[g]
    for t in infractions.INFRACTIONS.values()
    if t.famille in ("message", "image")
    for g in infractions.GRAVITES
}

# Fallback floor when nano returns an unknown/empty (category, gravity) pair but
# still flagged the message sanctionnable — deletion only, never a heavy action.
PLANCHER_DEFAUT = 0

# Categories that are never softened and always act: the veteran-clemency bonus
# is refused for these at gravity haute+, and (deletion aside) they are the hard
# floor of the policy.
CATEGORIES_SENSIBLES = frozenset(
    t.id for t in infractions.INFRACTIONS.values() if t.sensible)

# Categories banned on sight: a scam account (usually compromised, spamming
# every channel) is not "moderated", it is removed. For these the floor is the
# ban at every gravity, the `medium` confidence cap does not apply and veteran
# clemency never does. Still bounded by: the `low` confidence cap (no ban on a
# guess), the guild's `max_action` ceiling, and the mini senior confirmation of
# a nano-decided ban (§6.3, applied by the module).
CATEGORIES_BAN_DIRECT = frozenset(
    t.id for t in infractions.INFRACTIONS.values() if t.ban_direct)


# ---------------------------------------------------------------------------
# 3. Recidivism — weighted points with exponential (half-life) decay
# ---------------------------------------------------------------------------

POINTS_GRAVITE = {"basse": 1.0, "moyenne": 3.0, "haute": 7.0, "critique": 15.0}
DEMI_VIE_JOURS = 45.0

# Reliability of the sanction's source: a human weighs more than an automod, and
# an appeal is the tie-breaker.
POIDS_SOURCE = {
    "manuel":                1.5,   # posted by a human moderator
    "automod_confirme":      1.25,  # automod sanction whose appeal was REFUSED
    "automod":               1.0,   # automod sanction, never contested
    "automod_appel_accepte": 0.0,   # appeal ACCEPTED => false positive => 0 point
}

# Specialisation aggravates: re-offending in the same category counts for more.
MULT_MEME_CATEGORIE = 1.5


@dataclass
class SanctionPassee:
    """One past sanction, as consumed by the recidivism engine.

    ``source_fiabilite`` is a key of :data:`POIDS_SOURCE` (an accepted appeal
    yields ``automod_appel_accepte`` → weight 0, so a proven false positive never
    counts). The caller derives it from the sanction issuer + the appeal state.
    """
    categorie: str
    gravite: str
    date: datetime
    source_fiabilite: str = "automod"


def points_actifs(
    sanctions: List[SanctionPassee],
    categorie_courante: str,
    now: Optional[datetime] = None,
) -> float:
    """Sum of decayed, source-weighted recidivism points for a member."""
    now = now or datetime.now(timezone.utc)
    total = 0.0
    for s in sanctions:
        base = POINTS_GRAVITE.get(s.gravite, 0.0)
        if base <= 0.0:
            continue
        age_jours = (now - _aware(s.date)).total_seconds() / 86400.0
        if age_jours < 0:
            age_jours = 0.0
        decay = 0.5 ** (age_jours / DEMI_VIE_JOURS)
        poids = POIDS_SOURCE.get(s.source_fiabilite, 1.0)
        meme_cat = MULT_MEME_CATEGORIE if (s.categorie and s.categorie == categorie_courante) else 1.0
        total += base * decay * poids * meme_cat
    return total


def crans_recidive(points: float) -> int:
    """How many extra crans the active recidivism points add to the floor."""
    if points >= 40:
        return 3
    if points >= 15:
        return 2
    if points >= 5:
        return 1
    return 0


# ---------------------------------------------------------------------------
# 4. Guild config knobs
# ---------------------------------------------------------------------------

# Hard ceiling a guild can impose on what the automod is allowed to do.
PLAFOND_CONFIG = {"warn": 1, "mute": 6, "ban": 7}
MAX_ACTION_DEFAULT = "ban"

# Severity (1–5) global shift.
_SEVERITE_SHIFT = {1: -1, 2: 0, 3: 0, 4: 0, 5: 1}


@dataclass
class MembreInfo:
    """The member facts the barème needs (all trivially available in the event)."""
    anciennete_jours: float = 0.0


@dataclass
class ConfigBareme:
    """Guild-level barème configuration."""
    max_action: str = MAX_ACTION_DEFAULT
    #: Categories the guild opted out of AI sanctioning (kill-switch, annexe 5):
    #: a disabled category is capped to deletion only (cran 0).
    categories_desactivees: Tuple[str, ...] = ()
    #: Per-infraction server policy (``sanctions`` config key, normalised by
    #: ``infractions.normalize_sanctions``). Absent entry == "auto" == Moddy
    #: defaults. ``enabled=False`` joins ``categories_desactivees``.
    sanctions: Dict[str, dict] = field(default_factory=dict)

    def desactivees(self) -> frozenset:
        """Every disabled type: legacy list ∪ ``sanctions[cat].enabled == False``."""
        off = {c for c, e in (self.sanctions or {}).items()
               if isinstance(e, dict) and e.get("enabled") is False}
        return frozenset(off | set(self.categories_desactivees))

    @property
    def plafond_cran(self) -> int:
        return PLAFOND_CONFIG.get(self.max_action, CRAN_MAX)


# ---------------------------------------------------------------------------
# 5. The computation + its explainable breakdown
# ---------------------------------------------------------------------------

@dataclass
class Composante:
    """One line of the sanction breakdown (a step in the computation)."""
    code: str          # stable machine code (mapped to i18n by the caller)
    delta: int         # signed change this step applied to the running cran
    detail: str = ""   # short human hint (e.g. "insulte/moyenne", "8.2 pts")


@dataclass
class ResultatBareme:
    """The barème's output: the final cran, its actions and how it was reached."""
    cran: int
    actions: List[str]
    duree_heures: Optional[int]
    categorie: str
    gravite: str
    points_recidive: float
    composantes: List[Composante] = field(default_factory=list)
    #: cran ≥ 6 (mute 672 h / ban) decided purely by automod → flag for review
    #: (session-6 mini confirmation; today it only highlights the alert card).
    needs_review: bool = False
    #: Profile infractions only (``profil_*``): what to do with the profile.
    #: ``hold`` = timeout until the profile is fixed; ``alert`` = alert card
    #: only, no sanction; ``rename_warn`` = reset nickname + warn; ``bareme`` =
    #: use the cran ladder like a message. ``None`` for every other type (and
    #: for a disabled type). Applied by the profile feature, not the barème.
    action_profil: Optional[str] = None
    #: Exact timeout length in seconds (``None`` when no timeout is planned).
    #: ``duree_heures`` is kept for older readers (whole hours, rounded up).
    duree_secondes: Optional[int] = None
    #: A moderator must approve the sanction actions in the alert channel first.
    require_approval: bool = False

    @property
    def sanction_reelle(self) -> bool:
        """Whether a real sanction (beyond deletion) is applied."""
        return any(a in ("warn", "mute", "kick", "ban") for a in self.actions)


def _hours(seconds: Optional[int]) -> Optional[int]:
    return None if seconds is None else -(-int(seconds) // 3600)


def _ladder_result(cran: int, **kw) -> "ResultatBareme":
    """A result carrying the ladder's actions for ``cran`` (auto mode)."""
    actions, duree = ladder_for(cran)
    seconds = duree * 3600 if "mute" in actions and duree else None
    return ResultatBareme(cran=cran, actions=actions, duree_heures=duree,
                          duree_secondes=seconds, **kw)


def calculer(
    verdict,
    sanctions_passees: List[SanctionPassee],
    membre: MembreInfo,
    *,
    severite_guild: int = 3,
    config: Optional[ConfigBareme] = None,
    now: Optional[datetime] = None,
) -> ResultatBareme:
    """Compute the sanction cran for a qualified verdict.

    ``verdict`` is any object carrying ``categorie`` / ``gravite`` / ``confiance``
    (an :class:`core.automod.schemas.Decision` fits). ``sanctions_passees`` is the
    member's recent history, ``membre`` their server tenure, ``severite_guild``
    the 1–5 dial and ``config`` the guild ceiling / kill-switches.

    Returns a :class:`ResultatBareme` whose ``composantes`` explain the cran
    line by line — the whole point of the deterministic barème.
    """
    config = config or ConfigBareme()
    now = now or datetime.now(timezone.utc)
    categorie = getattr(verdict, "categorie", "") or ""
    gravite = getattr(verdict, "gravite", "basse") or "basse"
    confiance = getattr(verdict, "confiance", "low") or "low"

    composantes: List[Composante] = []

    # Kill-switch: a disabled category never earns more than deletion.
    if categorie in config.desactivees():
        composantes.append(Composante("categorie_desactivee", 0, categorie))
        return _ladder_result(
            0, categorie=categorie, gravite=gravite, points_recidive=0.0,
            composantes=composantes,
        )

    typ = infractions.get(categorie)
    entree = (config.sanctions or {}).get(categorie)
    entree = entree if isinstance(entree, dict) else {}
    # Legacy ``crans`` entries are upgraded on the fly (normalised configs
    # already carry ``actions``).
    entree = infractions.migrate_entry(categorie, entree)
    perso = typ is not None and entree.get("mode") == "perso"
    require_approval = entree.get("require_approval") is True and (
        typ is None or typ.famille != "profil")
    plan_actions: List[str] = []
    plan_timeout: Optional[int] = None

    action_profil: Optional[str] = None
    if typ is not None and typ.famille == "profil":
        action_profil = entree.get("action_profil") or typ.default_profile_action

    # -- Floor -----------------------------------------------------------
    if perso:
        plan = (entree.get("by_gravity") or {}).get(gravite)
        plan = plan if isinstance(plan, dict) and "actions" in plan else entree
        if "actions" in plan:
            plan_actions = act.normalize_actions(plan.get("actions"))
        else:
            plan_actions = act.cran_to_plan(typ.plancher.get(gravite, PLANCHER_DEFAUT))[0]
        if "timeout" in plan_actions:
            plan_timeout = act.coerce_timeout_seconds(plan.get("timeout_seconds"))
        if "kick" in plan_actions and config.plafond_cran < CRAN_MAX:
            # A kick removes the member: only allowed when the server lets
            # automod ban. Under a lower ceiling it becomes the longest timeout.
            plan_actions = [a for a in plan_actions if a != "kick"] + ["timeout"]
            plan_timeout = act.TIMEOUT_MAX_SECONDS
        plancher = act.floor_cran(plan_actions, plan_timeout)
        code_plancher = "plancher_perso"
    else:
        default = typ.plancher.get(gravite, PLANCHER_DEFAUT) if typ else PLANCHER_DEFAUT
        plancher = PLANCHER.get((categorie, gravite), default)
        code_plancher = "plancher"
    cran = plancher
    composantes.append(Composante(code_plancher, plancher, f"{categorie or '?'}/{gravite}"))

    # -- Recidivism ------------------------------------------------------
    points = points_actifs(sanctions_passees, categorie, now)
    if not perso or entree.get("recidive", True) is not False:
        add_recidive = crans_recidive(points)
        cran += add_recidive
        if add_recidive:
            composantes.append(Composante("recidive", add_recidive, f"{points:.1f} pts"))

    # -- a) Guild severity (global shift) --------------------------------
    #    A custom ladder ("perso") skips severity, veteran clemency and the
    #    fresh-account malus: the server gets exactly what it chose.
    if not perso:
        sev = _clamp_severite(severite_guild)
        shift = _SEVERITE_SHIFT[sev]
        cran += shift
        if shift:
            composantes.append(Composante("severite", shift, f"serveur {sev}"))

    # -- b) nano confidence cap (never mute/ban on weak confidence) ------
    #    low  => at worst a warn (cran 1); medium => never mute >48 h nor ban.
    ceiling = {"low": 1, "medium": 4}.get(confiance)
    if confiance == "medium" and categorie in CATEGORIES_BAN_DIRECT:
        ceiling = None
    if ceiling is not None and cran > ceiling:
        composantes.append(Composante("confiance", ceiling - cran, confiance))
        cran = ceiling

    # -- c) Veteran clemency (never on sensitive categories / high gravity)
    veteran = (
        not perso
        and membre.anciennete_jours >= 90
        and not sanctions_passees
        and gravite in ("basse", "moyenne")
        and categorie not in CATEGORIES_SENSIBLES
        and categorie not in CATEGORIES_BAN_DIRECT
    )
    if veteran and cran > 0:
        cran -= 1
        composantes.append(Composante("veteran", -1, "≥90 j, casier vierge"))

    # -- d) Fresh-account malus ------------------------------------------
    if not perso and membre.anciennete_jours < 7:
        cran += 1
        composantes.append(Composante("compte_recent", 1, "<7 j"))

    # -- e) Guild hard ceiling (max_action) ------------------------------
    plafond = config.plafond_cran
    if cran > plafond:
        delta = plafond - cran
        cran = plafond
        composantes.append(Composante("plafond", delta, config.max_action))

    # -- Clamp (keep the breakdown honest: record it if it bites) --------
    borne = max(CRAN_MIN, min(CRAN_MAX, cran))
    if borne != cran:
        composantes.append(Composante("borne", borne - cran, ""))
        cran = borne

    if perso and cran == plancher:
        # Untouched floor: exactly what the server chose (exact timeout included).
        actions, seconds = act.plan_to_internal(plan_actions, plan_timeout)
        duree = _hours(seconds)
    elif perso:
        # Escalated (recidivism) or lowered (confidence / ceiling): the sanction
        # follows the ladder, the light actions the server chose are kept.
        actions, seconds = act.rebuild_for_cran(plan_actions, cran)
        duree = _hours(seconds)
    else:
        actions, duree = ladder_for(cran)
        seconds = duree * 3600 if "mute" in actions and duree else None
    if not any(a in actions for a in ("warn", "mute", "kick", "ban")):
        require_approval = False
    return ResultatBareme(
        cran=cran, actions=actions, duree_heures=duree, duree_secondes=seconds,
        categorie=categorie, gravite=gravite, points_recidive=points,
        composantes=composantes, needs_review=cran >= 6,
        action_profil=action_profil, require_approval=require_approval,
    )


# ---------------------------------------------------------------------------
# 6. Heavy-sanction confirmation downgrade (session 6.3)
# ---------------------------------------------------------------------------

def appliquer_non_confirme(res: ResultatBareme) -> ResultatBareme:
    """Cap an UNCONFIRMED heavy sanction to ``CONFIRM_UNCONFIRMED_CRAN`` (mute 48h).

    Called by the module when a heavy (cran ≥ 6) nano decision failed the mini
    senior review (§6.3): the proposed ban/max-mute is degraded to a bounded mute
    and a human keeps the last word via the alert card's review affordance. A
    ``confirmation_refusee`` line is appended so the breakdown stays honest, and
    ``needs_review`` stays set so the card still flags it for a moderator. A
    sanction already at/under the cap is returned unchanged.
    """
    from . import constants
    cap = constants.CONFIRM_UNCONFIRMED_CRAN
    if res.cran <= cap:
        return res
    composantes = list(res.composantes)
    composantes.append(Composante("confirmation_refusee", cap - res.cran, ""))
    actions, seconds = act.rebuild_for_cran(
        act.to_stored(res.actions), cap)
    return ResultatBareme(
        cran=cap, actions=actions, duree_heures=_hours(seconds),
        duree_secondes=seconds, categorie=res.categorie, gravite=res.gravite,
        points_recidive=res.points_recidive, composantes=composantes,
        needs_review=True, action_profil=res.action_profil,
        require_approval=res.require_approval,
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _clamp_severite(value) -> int:
    try:
        v = int(value)
    except (TypeError, ValueError):
        return 3
    return max(1, min(5, v))


def _aware(dt: datetime) -> datetime:
    """Coerce a naive datetime to UTC-aware so arithmetic never raises."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


