"""
Tunable constants for the automod pipeline.

All of these are starting values. ``SEUIL_EMBEDDING`` in particular must be
calibrated against real server traffic — see ``docs/features/AUTOMOD.md``.
"""

# --- Embedding (step 4) -----------------------------------------------------

# Cosine-similarity threshold above which a message is routed to nano.
# Below it, the message is dropped (no decision).
SEUIL_EMBEDDING: float = 0.45

# Per-guild severity dial (1 = lenient, 5 = strict). It scales BOTH detection
# sensitivity (the embedding threshold below) and how harsh nano is told to be.
SEVERITY_DEFAULT: int = 3
SEVERITY_MIN: int = 1
SEVERITY_MAX: int = 5
# Lower threshold = more messages reach nano. Higher severity → lower threshold.
SEVERITY_EMBEDDING_THRESHOLDS = {
    1: 0.62,
    2: 0.54,
    3: 0.47,
    4: 0.41,
    5: 0.35,
}


def clamp_severity(value) -> int:
    """Coerce an arbitrary value into the 1–5 severity range (default 3)."""
    try:
        v = int(value)
    except (TypeError, ValueError):
        return SEVERITY_DEFAULT
    return max(SEVERITY_MIN, min(SEVERITY_MAX, v))


def embedding_threshold_for(severity: int) -> float:
    """Embedding routing threshold for a given severity level."""
    return SEVERITY_EMBEDDING_THRESHOLDS.get(clamp_severity(severity), SEUIL_EMBEDDING)


def perso_threshold_for(severity: int) -> float:
    """Routing threshold of the custom-infraction similarity for a severity.

    ``PERSO_SIMILARITY_THRESHOLD`` at the default severity, shifted by the same
    delta the global embedding threshold moves with the dial (lenient = higher,
    strict = lower): 0.65 / 0.57 / 0.50 / 0.44 / 0.38 for severity 1..5.
    """
    delta = (embedding_threshold_for(severity)
             - SEVERITY_EMBEDDING_THRESHOLDS[SEVERITY_DEFAULT])
    return max(0.2, min(0.9, PERSO_SIMILARITY_THRESHOLD + delta))

# Embedding model used for both the references and incoming messages.
EMBEDDING_MODEL: str = "text-embedding-3-small"


# --- Embedding score cache (step 4 de-duplication) --------------------------
#
# The reference vectors are embedded once per process and never change, so the
# score of a given message is deterministic for the process lifetime. Caching it
# collapses repeated/identical messages (raid spam, copypasta floods) onto a
# single embedding call, and in-flight identical requests are additionally
# coalesced (single-flight) so a burst of N identical messages costs one call,
# not N. Purely an optimization — it can never change a decision, only avoid a
# redundant embedding call. See docs/features/AUTOMOD.md §5 (Volume note).
EMBED_CACHE_ENABLED: bool = True
# Hard cap on cached message scores (LRU eviction past this). ~4k short strings
# is a few hundred KB — negligible, and comfortably covers a busy server's
# working set of distinct messages.
EMBED_CACHE_MAX_ENTRIES: int = 4096
# Defensive freshness bound; correctness does not depend on it (the score is
# stable for the process lifetime). ``0`` disables expiry.
EMBED_CACHE_TTL_SECONDS: float = 1800.0  # 30 minutes


# --- Pre-filter (step 1) ----------------------------------------------------
#
# A message longer than this is truncated to its de-spammed (collapsed) form
# before embedding: a wall of text (or a repetition flood) never needs its full
# length embedded — the toxic phrase, if any, survives collapsing. Keeps the
# embed input bounded and the embedding-cache key stable across paddings.
PREFILTRE_MAX_CHARS: int = 1500


# --- nano (step 5) ----------------------------------------------------------

# nano model + sampling. This is classification, not generation: temperature 0
# removes needless randomness from what should be a deterministic verdict.
NANO_MODEL: str = "gpt-5.6-luna"
NANO_TEMPERATURE: float = 0.0
# The v2 verdict contract is lean (no free-form ladder reasoning), so 300 tokens
# is comfortably enough for the JSON object.
NANO_MAX_TOKENS: int = 300

# Context window sizing (messages preceding the target, same channel).
CONTEXTE_INITIAL: int = 12     # first call
CONTEXTE_MAX: int = 40         # absolute ceiling (cost + injection surface)
ROUNDS_MAX: int = 3            # max nano calls per message (1 initial + 2 re-asks)


# --- Verdict cache (step 5 de-duplication, session 4) -----------------------
#
# Symmetric to the embedding score cache but on nano *qualifications*. Same text
# in the same guild yields the same qualification (sanctionnable / categorie /
# gravite / citation / cible), so a copypasta raid that reaches nano costs ONE
# chat call instead of N. Only the qualification is cached — the barème (cran +
# recidivism) is recomputed every time, since the author's history differs. The
# cache is per-guild (guidance / severity differ per guild), short-lived, LRU
# bounded and single-flighted, exactly like the embedding cache. See
# docs/features/AUTOMOD.md §5.1.
VERDICT_CACHE_ENABLED: bool = True
VERDICT_CACHE_MAX_ENTRIES: int = 2048
VERDICT_CACHE_TTL_SECONDS: float = 600.0  # 10 minutes (guidance can change)


# --- Author aggregation window (anti-fragmentation, session 4) --------------
#
# Fragmented harassment ("je vais" / "te" / "retrouver" in three messages)
# individually clears the funnel — each fragment is empty on its own. A short
# sliding Redis buffer per (guild, channel, author) lets the pipeline judge the
# CONCATENATION when a message stops before nano and the buffer holds enough
# recent fragments. The concat is only routed through the cheap steps
# (blocklist + embedding); nano runs only if the combined text actually routes.
AGGREGATION_ENABLED: bool = True
AGGREGATION_WINDOW_SECONDS: int = 45
AGGREGATION_MAX_MESSAGES: int = 6
AGGREGATION_MIN_MESSAGES: int = 2


# --- Per-guild budget guard (session 4) -------------------------------------
#
# A safety net on the bill, independent of the gateway quotas. A Redis counter
# per (guild, UTC day) is bumped on every real nano call. Past the soft cap the
# funnel keeps running (embeddings are cents) but nano is reserved for the
# flagrant cases only — a regex hit, or an embedding score comfortably above the
# routing threshold (+ ``NANO_DEGRADED_SCORE_MARGIN``). No hard cut-off: the
# system degrades, it never goes blind. See docs/features/AUTOMOD.md §5.2.
NANO_DAILY_SOFT_CAP: int = 300
NANO_DEGRADED_SCORE_MARGIN: float = 0.10
# TTL on the daily counter key (48h so a key set just before UTC midnight still
# rotates cleanly), mirroring the gateway quota counters.
BUDGET_KEY_TTL_SECONDS: int = 172800


# --- Relationship graph & target reaction (session 5) -----------------------
#
# Two facts the raw text never carries: WHO talks to WHOM (familiarity) and HOW
# the target reacted. Per-pair counters are fed passively by existing listeners
# (reply / mention / positive reaction, ~0 cost), stored in Redis with a 60-day
# TTL, and decayed on read (half-life 30 days). A short post-message window then
# observes the target and classifies its reaction. Both are injected into nano's
# payload as TRUSTED server data — not user text — so nano can tell humour from
# genuine intent to harm. See docs/features/AUTOMOD.md §2ter and docs/archive/AUTOMOD_V2_PLAN.md
# (Session 5). Familiarity only ever ATTENUATES a verdict (never aggravates).
RELATION_ENABLED: bool = True
# 60-day TTL on the per-pair hash — no global graph to maintain, it self-expires.
RELATION_TTL_SECONDS: int = 60 * 86400
# Score half-life: a pair that stops interacting fades over ~a month.
RELATION_DECAY_HALFLIFE_DAYS: float = 30.0
# A reply back within this window counts as a mutual (reciprocal) exchange.
RELATION_MUTUAL_WINDOW_SECONDS: int = 300  # 5 minutes
# "haute" familiarity additionally requires the pair to be at least this old
# (a burst of interactions on day one is not yet a real relationship).
RELATION_MIN_AGE_DAYS_FOR_HAUTE: float = 7.0
# Weighted, decayed score thresholds (score = interactions + 2·mutual + 3·positive).
RELATION_SCORE_HAUTE: float = 40.0
RELATION_SCORE_MOYENNE: float = 12.0
RELATION_SCORE_FAIBLE: float = 3.0

# Familiarity levels (derived from the score above).
FAMILIARITE_HAUTE: str = "haute"
FAMILIARITE_MOYENNE: str = "moyenne"
FAMILIARITE_FAIBLE: str = "faible"
FAMILIARITE_AUCUNE: str = "aucune"

# Target-reaction observation: defer the verdict this long (asyncio, cancellable)
# to see how the target reacted before judging. Invisible latency, high precision.
REACTION_WAIT_SECONDS: int = 20
# Skip the wait for a flagrant regex hit (death threat / doxxing): a high
# indicative gravity means an immediate verdict, no 20-second observation.
REACTION_SKIP_SCORE: float = 0.85

# reaction_cible classifications (how the target reacted in the window).
REACTION_BANTER: str = "banter_reciproque"      # laughed along
REACTION_CONFLIT: str = "conflit_reciproque"     # replied on the same aggressive tone
REACTION_DETRESSE: str = "detresse_possible"     # deleted own messages / left the channel
REACTION_AUCUNE: str = "aucune"                  # nothing observable

# Categories where familiarity / banter is IGNORED at gravite haute+ — friends or
# not, this goes (mirrors the barème's CATEGORIES_SENSIBLES intent).
CATEGORIES_RELATION_IGNOREE = frozenset({
    "haine_discrimination", "incitation_automutilation", "harcelement_sexuel",
})


# --- Difficulty routing (nano → mini, session 6) ----------------------------
#
# Put the expensive model only where it earns its keep: ambiguous cases and heavy
# sanctions. A **free** heuristic (``core/automod/routing.py``) classifies each message
# that reaches the decision step as ``evident`` or ``ambigu`` BEFORE spending a
# call; ``evident`` goes to nano (current behaviour), ``ambigu`` to the smarter,
# pricier ``mini`` with twice the context. No AI call is spent to route. See
# docs/features/AUTOMOD.md §2quater and docs/archive/AUTOMOD_V2_PLAN.md (Session 6).
MINI_MODEL: str = "gpt-4.1-mini"
# A mini chat is lean like nano's v2 contract (same JSON verdict) — 300 is plenty.
MINI_MAX_TOKENS: int = 300

DIFFICULTE_EVIDENT: str = "evident"
DIFFICULTE_AMBIGU: str = "ambigu"

# A flagrant regex hit whose indicative score clears ``threshold + this`` is
# obviously ``evident`` (a clear-cut slur / threat needs no expensive re-read).
ROUTING_EVIDENT_REGEX_MARGIN: float = 0.15
# Messages this short carry too little to judge cheaply → ``ambigu`` (mini).
ROUTING_AMBIGU_MAX_WORDS: int = 3
# An embedding score sitting within this band of the routing threshold is in the
# grey zone → ``ambigu`` (mini) rather than a coin-flip nano verdict.
ROUTING_GRAY_ZONE_MARGIN: float = 0.05
# ``ambigu`` messages are judged with this multiple of the initial context.
AMBIGU_CONTEXT_MULTIPLIER: int = 2

# --- Heavy-sanction confirmation (session 6.3) ------------------------------
#
# Independently of routing: a heavy sanction (cran ≥ threshold) decided by nano
# must be confirmed by a binary ``mini`` senior review before it is applied. A
# refusal caps the cran to ``CONFIRM_UNCONFIRMED_CRAN`` (mute 48 h) and flags the
# card for a human — a human always keeps the last word.
CONFIRM_CRAN_THRESHOLD: int = 6
CONFIRM_UNCONFIRMED_CRAN: int = 4
CONFIRM_MAX_TOKENS: int = 120
# Mini calls (ambigu routing + confirmations) are counted with this weight in the
# per-guild budget guard: they are ~4× the price of a nano call.
MINI_BUDGET_WEIGHT: int = 4


# --- Laughter markers (single source of truth, session 6 / annexe A.3) ------
#
# Used by BOTH the difficulty router (``routing.py``, §6.1) and the target-reaction
# classifier (``relations.py``, §5.2). One source of truth avoids the two drifting
# apart. Word markers are matched against the spaced-normalised text (de-accented,
# repeats collapsed so "mdrrrr" → "mdr"); emoji markers are matched on the raw text
# (normalisation strips non-alphanumerics, so an emoji never survives it).
RIRE_MOTS = frozenset({
    "mdr", "ptdr", "lol", "lil", "lmao", "lmfao", "jpp", "jppp", "xd",
    "haha", "ahah", "hahah", "hihi", "jsp",
})
RIRE_EMOJIS = ("😂", "🤣", "😭", "💀", "😹")
# Combined view (annexe A.3): a single "RIRE_MARQUEURS" surface for callers that
# just want "is there any laughter marker here".
RIRE_MARQUEURS = frozenset(RIRE_MOTS | set(RIRE_EMOJIS))


# --- Server precedents (jurisprudence RAG, session 7) -----------------------
#
# The automod learns each server's LOCAL culture from human corrections, with no
# fine-tuning. Every human ruling (accepted/refused appeal, shadow "faux positif"
# / "correct" click) is stored as a **precedent**: the message, the human verdict
# and the embedding ALREADY computed by the funnel (reused, zero extra call at
# judgment time). Before a decision call, the current message's embedding is
# matched (cosine) against the guild's precedents; strong matches are injected
# into nano/mini as TRUSTED server data, and a near-identical "non_sanctionnable"
# precedent short-circuits the call entirely. See docs/features/AUTOMOD.md §2quinquies.
PRECEDENTS_ENABLED: bool = True
# How many top matches are injected into the decision prompt.
PRECEDENT_TOP_K: int = 3
# Minimum cosine similarity for a precedent to be injected at all.
PRECEDENT_MIN_SIMILARITE: float = 0.80
# Above this the prompt tells nano to give the precedent STRONG weight.
PRECEDENT_STRONG_SIMILARITE: float = 0.85
# At/above this, a "non_sanctionnable" precedent STOPS the funnel before the
# decision call (a human already ruled on near-identical text — no need to pay).
PRECEDENT_SHORTCUT_SIMILARITE: float = 0.97
# Hard cap of stored precedents per guild (oldest evicted past this).
PRECEDENT_MAX_PER_GUILD: int = 500
# In-process TTL of a guild's precedent set (service-side cache; bounds DB load
# to one query per guild per window while keeping matching in-process).
PRECEDENT_CACHE_TTL_SECONDS: float = 300.0
# Hard cap on how many guilds may hold a precedent set in memory at once. The
# TTL alone bounds the cache to "guilds active in the last 5 minutes", which is
# unbounded by design: at PRECEDENT_MAX_PER_GUILD 1536-dim float32 vectors, that
# is ~3 MB per guild, so a busy window could pin hundreds of megabytes. The
# least-recently-loaded guild is evicted past this; it only costs that guild one
# extra DB query on its next message.
PRECEDENT_CACHE_MAX_GUILDS: int = 50
# Bounded cache of the primary message embedding captured during scoring, so the
# precedent query reuses the funnel's embedding instead of paying a second call.
PRECEDENT_QUERY_VECTOR_CACHE: int = 256

# Human verdict labels stored on a precedent.
PRECEDENT_NON_SANCTIONNABLE: str = "non_sanctionnable"
PRECEDENT_SANCTIONNABLE: str = "sanctionnable"
# Where a precedent came from (for observability / admin display).
PRECEDENT_SOURCE_APPEL_ACCEPTE: str = "appel_accepte"
PRECEDENT_SOURCE_APPEL_REFUSE: str = "appel_refuse"
PRECEDENT_SOURCE_BOUTON_FP: str = "bouton_fp"
PRECEDENT_SOURCE_BOUTON_OK: str = "bouton_ok"


# --- Gateway call types -----------------------------------------------------

# Quota-gated chat call for a moderation decision (per guild).
CALL_TYPE_DECISION: str = "automod_decision"
# Quota-gated chat call for an AMBIGU moderation decision, routed to mini (§6.2).
CALL_TYPE_DECISION_MINI: str = "automod_decision_mini"
# Quota-gated binary mini confirmation of a heavy nano sanction (§6.3).
CALL_TYPE_CONFIRM: str = "automod_confirm"
# Quota-gated chat call for validating a server's rules text.
CALL_TYPE_RULES_CHECK: str = "automod_rules_check"
# Embedding call (not quota-gated, see docs/infra/API_GATEWAY.md).
CALL_TYPE_EMBED: str = "automod_embed"


# --- Signal sources ---------------------------------------------------------

SOURCE_REGEX: str = "regex"
SOURCE_EMBEDDING: str = "embedding"
SOURCE_NANO_FLAG: str = "signalé_par_nano"
# Automod images (§4.2/§4.3). A scam-anchor hit routes OCR/typed text to nano
# (like a regex hit); a known image hash and a SafeSearch verdict decide on
# their own (no nano).
SOURCE_ANCRES_SCAM: str = "ancres_scam"
SOURCE_IMAGE_HASH: str = "image_hash"
SOURCE_SAFESEARCH: str = "safesearch"
# Server-defined (custom) infractions: a keyword hit or an embedding match against
# the guild's own descriptions / examples routes the message to nano
# (docs/features/AUTOMOD.md §2sexies). Never decisional on its own.
SOURCE_PERSO: str = "perso"


# --- Custom (server-defined) infractions ------------------------------------
#
# The guild's custom infractions are routed WITHOUT any extra embedding call: the
# vector computed for the global harmful-reference score is reused (or, when the
# message was routed earlier by a cheaper step, never needed). The custom
# reference vectors (description + examples) are embedded once per config version
# and kept in memory per guild.
#
# Starting value, to calibrate on real traffic like SEUIL_EMBEDDING. Descriptions
# are more abstract than the short harmful phrases of references.json, so their
# cosine against a matching message sits a little lower — but a false route only
# costs one nano call (nano still judges cold), whereas a miss silently disables
# the feature, hence the threshold stays close to the global one. It is scaled by
# the server severity exactly like the global threshold (see perso_threshold_for).
PERSO_SIMILARITY_THRESHOLD: float = 0.50
# Confidence handed to the routing Signal of a keyword hit (an explicit,
# server-authored term: as sure as a medium-gravity regex hit, above the
# degraded-budget bar).
PERSO_KEYWORD_SCORE: float = 0.85
# Bounded in-memory cache of the per-guild custom reference vectors. A guild holds
# at most 10 infractions x (1 description + 5 examples) = 60 vectors (~370 KB of
# float32); typical servers hold a handful. LRU evicts idle guilds.
PERSO_REFS_CACHE_MAX_GUILDS: int = 256
PERSO_REFS_CACHE_TTL_SECONDS: float = 3600.0


# --- Verdict categories (canonical FR set, v2 contract) ---------------------
#
# nano's v2 contract emits one of these canonical French categories. The legacy
# detector/blocklist categories (``insultes``, ``menaces``, ``contenu_sexuel``…)
# and any old values stored on existing cases are folded onto this set via
# ``nano.CATEGORIE_ALIASES`` / ``nano.normalize_categorie`` so nothing needs a
# manual data migration.
CATEGORIE_PERSO: str = "infraction_perso"

CATEGORIES = (
    "insulte",
    "menace",
    "harcelement",
    "harcelement_sexuel",
    "haine_discrimination",
    "incitation_automutilation",
    "doxxing",
    "arnaque_scam",
    # A server-defined infraction: nano answers "infraction_perso" + a "perso"
    # P-id; the engine maps it to the real "perso:<id>" category.
    CATEGORIE_PERSO,
    # Explicit image content, decided by SafeSearch only (never by nano on text).
    "contenu_nsfw",
    # Gore / graphic violence in an image, decided by SafeSearch only.
    "contenu_choquant",
)

# Categories that structurally require a victim: an insult/threat/harassment
# with no target (or aimed at the author themselves) is not a real violation.
CATEGORIES_AVEC_VICTIME = frozenset({
    "insulte", "menace", "harcelement", "harcelement_sexuel",
})


# --- Gravity → indicative confidence map (regex signals) --------------------

# A regex match carries an *indicative* gravity, mapped to a confidence value
# passed to nano (purely indicative — nano remains the sole decider).
GRAVITE_TO_SCORE = {
    "basse": 0.55,
    "moyenne": 0.70,
    "haute": 0.85,
}


# --- Images (docs/features/AUTOMOD.md §4.2 image_scam / §4.3 image_nsfw) ----------

# Call types (quota-gated per guild, seeded in db/base.py).
CALL_TYPE_IMAGE_OCR: str = "automod_image_ocr"
CALL_TYPE_SAFESEARCH: str = "automod_safesearch"

# Model reading the text off a posted image (crypto-scam pipeline). Vision nano
# is ~$0.0001/image and costs no resident memory (vs a local OCR engine).
IMAGE_OCR_MODEL: str = "gpt-5.6-luna"
IMAGE_OCR_MAX_TOKENS: int = 700
# Longest side the image is downscaled to before OCR / SafeSearch (bytes on the
# wire and vision tokens scale with it; screenshots stay readable at 1280).
IMAGE_MAX_SIDE: int = 1280

# Which attachments are looked at.
IMAGE_MAX_BYTES: int = 8 * 1024 * 1024
IMAGE_MIN_SIDE: int = 128            # smaller = emoji/reaction image, ignored
IMAGE_MAX_PER_MESSAGE: int = 4
IMAGE_MAX_PIXELS: int = 40_000_000   # decompression-bomb guard
# Concurrent image jobs process-wide (download + decode + calls). Bounded so a
# raid of images cannot balloon resident memory.
IMAGE_CONCURRENCY: int = 4
IMAGE_QUEUE_MAX: int = 64

# Perceptual-hash matching against the team-validated hash DB: both hashes
# must be close (pHash tolerates re-encoding/resizing, dHash guards collisions).
PHASH_MAX_DISTANCE: int = 6
DHASH_MAX_DISTANCE: int = 10
# Verdict cache keyed on the image hash (Redis, global, all servers).
IMAGE_VERDICT_TTL_SECONDS: int = 30 * 86400

# Cross-post: the same image by the same author in N channels within the window
# (the signature of a compromised account spamming a scam).
CROSSPOST_WINDOW_SECONDS: int = 600
CROSSPOST_MIN_CHANNELS: int = 3

# Scam pre-rules (§4.2): OCR only when the risk score reaches this (or the guild
# enabled ``scan_all``).
SCAM_RISK_THRESHOLD: int = 2
# Scam-anchor score at which OCR/typed text is routed to nano.
SCAM_ANCHOR_THRESHOLD: float = 1.0

# SafeSearch budget (§4.3): the Google free tier is shared by all of Moddy.
SAFESEARCH_MONTHLY_CAP: int = 1000
SAFESEARCH_BURST: int = 30            # head start on the smoothed allowance
SAFESEARCH_NORMAL_TIER_RATIO: float = 0.7
NSFW_GUILD_DAILY_SHARE: int = 15      # SafeSearch calls per guild per day at most


# --- Member profiles (avatar / banner / names) -------------------------------
# docs/features/AUTOMOD.md "Profiles". SafeSearch on avatars and banners has its OWN
# monthly budget (gateway rule keyed "safe_search_profile") so profile checks can
# never starve the message images, and the other way round.

CALL_TYPE_PROFILE_SAFESEARCH: str = "automod_profile_safesearch"
#: Fallback when the gateway config cannot be read (env
#: ``GOOGLE_VISION_SAFESEARCH_PROFILE_MONTHLY`` sets the real, enforced cap).
PROFILE_SAFESEARCH_MONTHLY_CAP: int = 1000
PROFILE_SAFESEARCH_BURST: int = 15
PROFILE_SAFESEARCH_NORMAL_TIER_RATIO: float = 0.6
#: SafeSearch calls per guild per day at most (profile budget).
PROFILE_GUILD_DAILY_SHARE: int = 30
#: Verdict cache keyed on the Discord asset key / the normalized name.
PROFILE_ASSET_TTL_SECONDS: int = 30 * 86400
PROFILE_PSEUDO_TTL_SECONDS: int = 30 * 86400
#: Longest side an avatar / banner is requested at.
PROFILE_AVATAR_SIZE: int = 512
PROFILE_BANNER_SIZE: int = 1024
#: At most one banner REST fetch per user within this window.
PROFILE_BANNER_FETCH_INTERVAL_SECONDS: int = 600
#: A sanction already applied for the same asset / name is not repeated for it.
PROFILE_DONE_TTL_ASSET_SECONDS: int = 7 * 86400
PROFILE_DONE_TTL_PSEUDO_SECONDS: int = 86400
#: An accepted appeal clears that asset / name for this guild for this long.
PROFILE_ALLOW_TTL_SECONDS: int = 90 * 86400
#: Pending profile screenings process-wide (a raid of joins cannot pile up).
PROFILE_QUEUE_MAX: int = 200
#: A hold lasts one Discord timeout (28 d max); it is renewed when it has less
#: than this left and the profile is still flagged.
PROFILE_HOLD_DURATION_HOURS: int = 28 * 24
PROFILE_HOLD_RENEW_WINDOW_HOURS: int = 36


# ---------------------------------------------------------------------------
# Moderator approval (infraction option ``require_approval``)
# ---------------------------------------------------------------------------

#: How long an approval card stays actionable. A sanction applied days after
#: the message would be arbitrary: past this, the buttons only mark it expired.
APPROVAL_TTL_HOURS: int = 48
