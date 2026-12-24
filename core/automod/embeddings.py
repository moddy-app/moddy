"""
Step 4 — semantic detection via embeddings.

Reached only when the regex blocklist did not match. Captures toxicity without
keywords (veiled threats, "polite" harassment, calmly-worded incitement).

* Model: ``text-embedding-3-small`` (via ``bot.gateway.ai.embed`` — never the
  provider SDK directly).
* Reference phrases (``data/references.json``) are embedded **once** on first
  use and kept in memory, normalized.
* Score = max cosine similarity against the references.
* Single threshold ``SEUIL_EMBEDDING``: ``>=`` routes to nano, ``<`` stops.

Cosine is computed in pure Python (normalized dot product) to keep the package
dependency-free — no numpy.
"""

from __future__ import annotations

import array
import asyncio
import json
import logging
import math
from pathlib import Path
from typing import Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

from . import constants, custom_infractions
from .cache import MISS, LruTtlCache
from .normalize import collapse_repeats, normalize_spaced

logger = logging.getLogger("moddy.automod.embeddings")

_REFERENCES_PATH = Path(__file__).parent / "data" / "references.json"


def cache_key(content: str) -> str:
    """The key a message's score is memoised under.

    Collapsing + normalisation run **before** the key is derived (session 4.4)
    so a padded/repeated variant of a message shares its cache entry: "aaaa" and
    "aaaaa" both key onto "a", "Con" and "con" onto "con". Falls back to the raw
    text when normalisation empties it (e.g. an emoji-only message).
    """
    return collapse_repeats(content) or content


def _segment(content: str) -> List[str]:
    """Return the texts to embed for one message (usually just the message).

    A spammed/concatenated message ("je vais te tuer" ×40) embeds poorly: the
    repetition dilutes the vector below threshold. So we only do something extra
    **when an actual repetition is detected** — in that case we additionally
    embed the single de-duplicated unit, scored on its own. Normal messages
    cost exactly one embedding, as before.

    A message longer than ``PREFILTRE_MAX_CHARS`` is embedded as its de-spammed
    (collapsed) form only, truncated to the cap: a wall of text never needs its
    full length embedded, and the toxic phrase, if any, survives collapsing.
    """
    norm = normalize_spaced(content)
    collapsed = collapse_repeats(content)
    if len(content) > constants.PREFILTRE_MAX_CHARS:
        reduced = (collapsed or norm or content)[: constants.PREFILTRE_MAX_CHARS]
        return [reduced] if reduced else []
    candidates: List[str] = [content]
    # A genuine repetition shrank the text → score the bare unit too.
    if collapsed and collapsed != norm and len(collapsed) < len(norm):
        candidates.append(collapsed)
    return candidates

# An embed function: takes a list of texts, returns a list of vectors.
EmbedFn = Callable[[List[str]], Awaitable[List[List[float]]]]


def _normalize_vec(vec: Sequence[float]) -> "array.array":
    """Unit-normalise a vector into a **float32** ``array.array``.

    Every vector this engine keeps alive (the reference vectors, the cached
    query vectors) goes through here, so this is the single point that decides
    their in-memory representation. float32 is the same precision the precedents
    are stored with on disk, and it costs ~8x less RAM than a list of Python
    floats; the resulting rounding is ~1e-6 on a dot product, far below any
    similarity threshold in :mod:`core.automod.constants`.
    """
    norm = math.sqrt(sum(x * x for x in vec))
    if norm == 0.0:
        return array.array("f", vec)
    return array.array("f", [x / norm for x in vec])


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _retrieve_result(fut: "asyncio.Future") -> None:
    """Done-callback that marks a single-flight future's result as retrieved.

    Guarantees the "Future exception was never retrieved" warning never fires
    when a scoring computation raised and no waiter happened to be attached.
    """
    if not fut.cancelled():
        fut.exception()  # retrieving is enough; the value/None is discarded


class EmbeddingEngine:
    """Holds the normalized reference vectors and scores incoming messages."""

    def __init__(
        self,
        embed_fn: EmbedFn,
        *,
        cache: Optional[LruTtlCache] = None,
    ):
        self._embed_fn = embed_fn
        self._ref_vectors: List["array.array"] = []
        self._ref_categories: List[str] = []
        # References learned from the Moddy team labeling queue
        # (``automod_learned_references``): already-normalised vectors, scored
        # exactly like the static ones. Kept apart so a reload never re-embeds
        # the static set.
        self._learned_vectors: List["array.array"] = []
        self._learned_categories: List[str] = []
        self._ready = False
        # Score cache: exact message text → (score, category). Deterministic for
        # the process lifetime (references are embedded once), so memoising it is
        # safe and never alters a decision. ``None`` builds the default cache
        # from constants; a disabled cache is a max_entries=0 instance (no-op).
        if cache is None:
            cache = LruTtlCache(
                max_entries=(
                    constants.EMBED_CACHE_MAX_ENTRIES
                    if constants.EMBED_CACHE_ENABLED
                    else 0
                ),
                ttl_seconds=constants.EMBED_CACHE_TTL_SECONDS,
            )
        self._cache: LruTtlCache = cache
        # Single-flight: coalesce concurrent identical scoring requests (a burst
        # of identical raid messages) onto one embedding call.
        self._inflight: Dict[str, "asyncio.Future"] = {}
        # Session 7: a small bounded cache of the PRIMARY message vector captured
        # while scoring, so the precedent query reuses the funnel's embedding
        # instead of paying a second call. Vectors are large (~1536 floats), so
        # this is deliberately tiny — it only has to cover the in-flight message
        # between routing (score) and the decision step (precedent match).
        self._vector_cache: LruTtlCache = LruTtlCache(
            max_entries=constants.PRECEDENT_QUERY_VECTOR_CACHE,
            ttl_seconds=constants.PRECEDENT_CACHE_TTL_SECONDS,
        )
        # Custom (server-defined) infraction references: reference-text digest →
        # normalised vectors aligned with ``custom_infractions.reference_texts``.
        # Keyed by CONTENT, not by guild: servers that added the same template in
        # the same language share one embedding call and one set of vectors, and
        # editing an infraction simply produces a new digest (the old entry ages
        # out of the LRU).
        self._custom_cache: LruTtlCache = LruTtlCache(
            max_entries=constants.PERSO_REFS_CACHE_MAX_GUILDS,
            ttl_seconds=constants.PERSO_REFS_CACHE_TTL_SECONDS,
        )
        self._custom_inflight: Dict[str, "asyncio.Future"] = {}

    @property
    def ready(self) -> bool:
        return self._ready

    def cache_stats(self) -> dict:
        """Score-cache counters plus the current in-flight coalescing count."""
        stats = self._cache.stats()
        stats["inflight"] = len(self._inflight)
        return stats

    @property
    def learned_count(self) -> int:
        return len(self._learned_vectors)

    def set_learned(self, vectors: List["array.array"], categories: List[str]) -> None:
        """Replace the learned references (normalised vectors) and drop cached
        scores — a cached score predates the new references."""
        self._learned_vectors = [_normalize_vec(v) for v in vectors]
        self._learned_categories = list(categories)
        self._cache.clear()

    def add_learned(self, vector: "array.array", categorie: str) -> None:
        """Append one learned reference (normalised) and drop cached scores."""
        self._learned_vectors.append(_normalize_vec(vector))
        self._learned_categories.append(categorie)
        self._cache.clear()

    def max_similarity_to_learned(self, vector: "array.array") -> float:
        """Highest cosine between ``vector`` and a learned reference (dedup)."""
        query = _normalize_vec(vector)
        return max((_dot(v, query) for v in self._learned_vectors), default=-1.0)

    @staticmethod
    def load_reference_texts() -> Tuple[List[str], List[str]]:
        """Return (texts, categories) from references.json."""
        with open(_REFERENCES_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        texts: List[str] = []
        categories: List[str] = []
        for category, payload in data.get("categories", {}).items():
            for example in payload.get("exemples", []):
                texts.append(example)
                categories.append(category)
        return texts, categories

    async def ensure_ready(self) -> bool:
        """Embed the reference phrases once. Safe to call repeatedly."""
        if self._ready:
            return True
        texts, categories = self.load_reference_texts()
        if not texts:
            logger.warning("automod: no embedding reference phrases found")
            return False
        vectors = await self._embed_fn(texts)
        if not vectors or len(vectors) != len(texts):
            logger.error("automod: reference embedding returned unexpected size")
            return False
        self._ref_vectors = [_normalize_vec(v) for v in vectors]
        self._ref_categories = categories
        self._ready = True
        logger.info("automod: embedded %d reference phrases", len(texts))
        return True

    async def score(self, content: str) -> Optional[Tuple[float, str]]:
        """Return (max_cosine, best_category) or None if scoring unavailable.

        Results are memoised on the exact message text (deterministic for the
        process lifetime) and concurrent identical requests are coalesced onto a
        single embedding call, so repeated/flooded messages cost one call, not N.
        """
        if not self._ready:
            return None

        # The cache key is the collapsed/normalised form (session 4.4), so padded
        # or re-cased variants of a message share one entry and one embed call.
        key = cache_key(content)

        cached = self._cache.get(key)
        if cached is not MISS:
            return cached

        # Coalesce a burst of identical in-flight requests onto one computation.
        pending = self._inflight.get(key)
        if pending is not None:
            return await pending

        loop = asyncio.get_event_loop()
        future: "asyncio.Future" = loop.create_future()
        future.add_done_callback(_retrieve_result)
        self._inflight[key] = future
        try:
            result = await self._compute_score(content)
        except BaseException as exc:  # propagate to this caller and any waiters
            self._inflight.pop(key, None)
            if not future.done():
                future.set_exception(exc)
            raise
        else:
            # Only cache real results — never a transient None (not-ready / empty
            # embedding response), so a blip doesn't get pinned in the cache.
            if result is not None:
                self._cache.set(key, result)
            self._inflight.pop(key, None)
            if not future.done():
                future.set_result(result)
            return result

    async def _compute_score(self, content: str) -> Optional[Tuple[float, str]]:
        """Embed ``content`` and return (max_cosine, best_category) or None.

        Long content is segmented (sentences + windows + de-spammed form) and
        the **max** cosine across every segment is returned, so a toxic phrase
        buried in or diluted by a long/spam message is still caught.
        """
        if not self._ready:
            return None
        segments = _segment(content)
        if not segments:
            return None
        vectors = await self._embed_fn(segments)
        if not vectors:
            return None
        # Session 7: stash the normalised PRIMARY vector so a later precedent
        # query (same message) reuses it without a second embedding call.
        self._vector_cache.set(cache_key(content), _normalize_vec(vectors[0]))
        refs = list(zip(self._ref_vectors, self._ref_categories))
        if self._learned_vectors:
            refs += list(zip(self._learned_vectors, self._learned_categories))

        def _best() -> Tuple[float, str]:
            # Pure-Python dot products over ~1536-dim vectors: tens of ms per
            # message x segments x references. Off the event loop, so a busy
            # automod server cannot delay interaction acknowledgements.
            best_score = -1.0
            best_cat = ""
            for raw in vectors:
                query = _normalize_vec(raw)
                for vec, cat in refs:
                    sim = _dot(vec, query)
                    if sim > best_score:
                        best_score = sim
                        best_cat = cat
            return best_score, best_cat

        return await asyncio.to_thread(_best)

    async def score_with_vector(
        self, content: str,
    ) -> Optional[Tuple[float, str, Optional["array.array"]]]:
        """Like :meth:`score`, but also returns the message's embedding vector.

        Returns ``(score, categorie, vector)``. ``score`` is ``-1.0`` and
        ``categorie`` ``""`` when the global references are unavailable (not
        ready) — the vector alone is still useful to the custom-infraction
        routing. ``None`` when neither is available.

        The vector is the one captured while scoring (``embed_query`` reads the
        same bounded cache), so a message is embedded **once** whether or not the
        guild has custom infractions: this method never adds an embedding call to
        a message that :meth:`score` already embedded.
        """
        scored = await self.score(content)
        vector = await self.embed_query(content)
        if scored is None and vector is None:
            return None
        score, categorie = scored if scored is not None else (-1.0, "")
        return score, categorie, vector

    async def custom_references(
        self, infractions: Sequence[dict],
    ) -> List[Tuple["array.array", str]]:
        """Normalised ``[(vector, perso_id)]`` of a guild's custom infractions.

        Each infraction's description and examples are embedded **once** per
        content version (one batched call, cached by content digest, concurrent
        identical requests single-flighted) and then reused for every message.
        Goes through the same embed function as the global references, i.e. the
        gateway's ``automod_embed`` call type. Returns ``[]`` when there is
        nothing to embed or the embedding is unavailable — a failure is never
        cached, so the next message retries.
        """
        refs = custom_infractions.reference_texts(infractions)
        if not refs:
            return []
        digest = custom_infractions.references_digest(refs)

        cached = self._custom_cache.get(digest)
        if cached is not MISS:
            return [(v, pid) for v, (pid, _t) in zip(cached, refs)]

        pending = self._custom_inflight.get(digest)
        if pending is not None:
            vectors = await pending
        else:
            loop = asyncio.get_event_loop()
            future: "asyncio.Future" = loop.create_future()
            future.add_done_callback(_retrieve_result)
            self._custom_inflight[digest] = future
            try:
                raw = await self._embed_fn([text for _pid, text in refs])
                vectors = ([_normalize_vec(v) for v in raw]
                           if raw and len(raw) == len(refs) else None)
            except BaseException as exc:
                self._custom_inflight.pop(digest, None)
                if not future.done():
                    future.set_exception(exc)
                raise
            else:
                if vectors is not None:
                    self._custom_cache.set(digest, vectors)
                self._custom_inflight.pop(digest, None)
                if not future.done():
                    future.set_result(vectors)
        if not vectors:
            return []
        return [(v, pid) for v, (pid, _t) in zip(vectors, refs)]

    @staticmethod
    def best_custom_match(
        vector: Optional[Sequence[float]],
        references: Sequence[Tuple["array.array", str]],
    ) -> Optional[Tuple[float, str]]:
        """``(max_cosine, perso_id)`` of ``vector`` against the references."""
        if vector is None or not references:
            return None
        query = _normalize_vec(vector)
        best: Optional[Tuple[float, str]] = None
        for ref, pid in references:
            sim = _dot(ref, query)
            if best is None or sim > best[0]:
                best = (sim, pid)
        return best

    async def embed_query(self, content: str) -> Optional["array.array"]:
        """Return the **normalised** primary embedding vector of ``content``.

        Used by the server-precedents matcher (session 7). Reuses the vector
        captured while scoring when available (the common path: a message routed
        by embedding was already embedded), so no extra call is paid there. A
        message routed by regex (never embedded) pays one embedding call here —
        but only when the guild actually has precedents to match against, so the
        cost is bounded to servers that have taught the bot something. Needs no
        reference vectors (it embeds the message alone), so it works even before
        ``ensure_ready``. Returns ``None`` if the embedding is unavailable.
        """
        key = cache_key(content)
        cached = self._vector_cache.get(key)
        if cached is not MISS:
            return cached
        segments = _segment(content)
        if not segments:
            return None
        try:
            vectors = await self._embed_fn([segments[0]])
        except Exception:  # noqa: BLE001 — precedents are best-effort
            return None
        if not vectors:
            return None
        vec = _normalize_vec(vectors[0])
        self._vector_cache.set(key, vec)
        return vec

    @staticmethod
    def passes_threshold(score: float, threshold: Optional[float] = None) -> bool:
        return score >= (constants.SEUIL_EMBEDDING if threshold is None else threshold)
