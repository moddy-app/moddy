"""
Dataclasses for the automod pipeline.

These types are deliberately Discord-agnostic: the calling module converts
``discord.Message`` objects into :class:`TargetMessage` / :class:`ContextMessage`
and provides :class:`AuthorHistory`. The pipeline only ever sees plain strings
and opaque ids, which keeps it testable and limits the prompt-injection surface.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional


# Where the judged text comes from. "texte" is an ordinary message; the image
# origins are set by the automod image features (docs/features/AUTOMOD.md §4.2/§4.3).
ORIGINE_TEXTE = "texte"
ORIGINE_IMAGE_OCR = "image_ocr"        # text OCR-extracted from a posted image
ORIGINE_IMAGE_HASH = "image_hash"      # known image (perceptual hash, team-validated)
ORIGINE_IMAGE_NSFW = "image_nsfw"      # Google SafeSearch verdict
ORIGINES_IMAGE = frozenset({ORIGINE_IMAGE_OCR, ORIGINE_IMAGE_HASH, ORIGINE_IMAGE_NSFW})
# Member profiles (docs/features/AUTOMOD.md "Profiles"): there is no message, the
# judged thing is a name (text, through the funnel) or an avatar / banner (image).
ORIGINE_PROFIL_PSEUDO = "profil_pseudo"
ORIGINE_PROFIL_AVATAR = "profil_avatar"
ORIGINE_PROFIL_BANNIERE = "profil_banniere"
ORIGINES_PROFIL = frozenset({ORIGINE_PROFIL_PSEUDO, ORIGINE_PROFIL_AVATAR,
                             ORIGINE_PROFIL_BANNIERE})


@dataclass
class TargetMessage:
    """The single message under judgement."""
    id: str
    author_id: str
    content: str
    # "texte" (default) or "image_ocr" — the latter tells nano the content is
    # noisy OCR text read off an image the author posted. A content ORIGIN, not
    # a detection signal: nano still judges cold.
    origine: str = ORIGINE_TEXTE


@dataclass
class ImageMeta:
    """What the automod knows about the image behind an image decision.

    Plain data (no bytes): the raw image stays with the caller, which re-uploads
    it on the alert card / team review card.
    """
    phash: str = ""                 # 16-hex perceptual hash
    dhash: str = ""                 # 16-hex difference hash
    filename: str = ""
    safesearch: dict = field(default_factory=dict)   # Google likelihoods, if checked
    ancres: List[str] = field(default_factory=list)  # scam anchors found in the OCR
    score_ancres: float = 0.0
    hash_match: Optional[dict] = None  # {id, distance, kind} when a known hash matched
    cross_post: int = 0             # channels the same image was posted in (same author)
    # Every [channel_id, message_id] where the same author posted this image
    # within the cross-post window — all of them go when the image is sanctioned.
    copies: List[List[int]] = field(default_factory=list)


@dataclass
class ContextMessage:
    """A message preceding the target in the same channel (opaque ids)."""
    id: str
    author_id: str
    content: str


@dataclass
class AuthorHistory:
    """Moderation history of the target's author, supplied by the caller."""
    cases_total: int = 0
    # Each item: {"type": str, "date": "YYYY-MM-DD", "raison": str}
    sanctions_recentes: List[dict] = field(default_factory=list)
    # Messages of this author that ALREADY received a sanction (so nano never
    # re-punishes the current message for conduct that belongs to an earlier
    # one). Each item: {"id": str, "extrait": str}.
    messages_deja_moderes: List[dict] = field(default_factory=list)

    def to_payload(self) -> dict:
        return {
            "cases_total": self.cases_total,
            "sanctions_recentes": self.sanctions_recentes,
            "messages_deja_moderes": self.messages_deja_moderes,
        }


@dataclass
class Signal:
    """A detection signal handed to nano. Never decisional on its own."""
    source: str            # "regex" | "embedding" | "signalé_par_nano"
    categorie: str
    score_confiance: float

    def to_payload(self) -> dict:
        return {
            "source": self.source,
            "categorie": self.categorie,
            "score_confiance": round(float(self.score_confiance), 4),
        }


@dataclass
class BlocklistEntry:
    """A compiled regex entry of the explicit-term blocklist."""
    pattern: re.Pattern
    categorie: str
    gravite_indicative: str   # "basse" | "moyenne" | "haute"
    compact: bool = False     # match against the separator-stripped form


@dataclass
class Decision:
    """The pipeline's output contract (see docs/features/AUTOMOD.md §2)."""
    message_id: str
    auteur_id: str
    sanctionnable: bool
    # ⊆ {"ban", "kick", "mute", "warn", "supprimer"}. In v2 these are decided by the
    # deterministic barème (core/automod/bareme.py), NOT by nano: the pipeline leaves
    # them empty and the module fills them from the barème's cran.
    actions: List[str]
    categorie: str              # canonical FR category (see nano.CATEGORIES)
    gravite: str                # basse | moyenne | haute | critique
    raison: str                 # FACTUAL only: what the message contains / which rule it breaks
    explication: str            # 1–2 sentences: WHY this decision (the reasoning)
    confiance: str              # low | medium | high
    signal_source: str          # "regex" | "embedding" | "signalé_par_nano"
    score_detecteur: float      # detector input score
    a_reverifier: List[str] = field(default_factory=list)
    duree_heures: int = 0       # sanction duration in hours (0 = permanent); barème-owned in v2
    duree_secondes: int = 0     # exact timeout length in seconds (0 = none); barème-owned
    # v2 grounding contract (docs/features/AUTOMOD.md §2).
    citation: str = ""          # verbatim substring of the target that justifies the category
    cible: str = "aucune"       # "membre" | "auteur_lui_meme" | "groupe" | "aucune"
    # Set when a deterministic grounding guard voided an otherwise-sanctionnable
    # verdict (motif, e.g. "grounding_citation_absente"). None when clean. Kept
    # for logs / the alert card so avoided false positives are observable.
    rejet_grounding: Optional[str] = None
    # Anti-fragmentation (session 4): when this decision was reached by judging
    # the CONCATENATION of several consecutive messages by the same author
    # (fragmented harassment), these carry the fragment message ids the caller
    # must act on (delete all N) and the combined text that was judged. Empty for
    # an ordinary single-message decision.
    agregat_de: List[str] = field(default_factory=list)
    agregat_contenu: str = ""
    # Difficulty routing (session 6): which model produced this verdict —
    # "nano" (evident) or "mini" (ambigu). Drives the heavy-sanction confirmation
    # (§6.3): only a nano-decided heavy cran needs a mini senior review.
    decideur: str = "nano"
    # Calibrated confidence (annexe A.2, TODO): if the gateway ever exposes token
    # logprobs, derive confidence from the probability of the `sanctionnable`
    # token instead of the model's self-report. Interface only — left None until
    # the gateway can supply logprobs.
    confiance_calibree: Optional[float] = None
    # Server precedents (session 7): set when a near-identical `non_sanctionnable`
    # precedent short-circuited the decision before any model call (deterministic
    # shortcut, §7.3). Carries {similarite, message} for logs / the card. None
    # when no precedent shortcut fired.
    precedent_applique: Optional[dict] = None
    # Images (docs/features/AUTOMOD.md §4.2/§4.3): where the judged text came from,
    # the text actually judged when it is not ``message.content`` (the OCR of an
    # image), and the image facts. ``doute`` carries the motif when the pipeline
    # was unsure — such a decision is copied to the Moddy team labeling queue.
    origine: str = ORIGINE_TEXTE
    contenu_juge: str = ""
    image: Optional[ImageMeta] = None
    doute: Optional[str] = None
    # Member profiles: the category the funnel itself answered before the
    # profile feature re-labelled the verdict ``profil_pseudo`` (audit trail).
    categorie_origine: str = ""
