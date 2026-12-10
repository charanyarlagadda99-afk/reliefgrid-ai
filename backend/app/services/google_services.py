"""
Google Cloud & Gemini domain service adapters:
1. Multilingual Field Report Normalization (Google Cloud Translation v2 REST -> Gemini Multilingual -> deterministic).
2. Semantic Relief Centre & Duplicate Incident Matching (Gemini Embeddings `gemini-embedding-001` -> offline lexical similarity).
"""
from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic import BaseModel, Field

from app.config import get_settings
from app.observability import log_operational_event, redact_secrets

GOOGLE_TRANSLATE_V2_URL = "https://translation.googleapis.com/language/translate/v2"


class MultilingualNormalizationResult(BaseModel):
    original_text: str
    canonical_english_text: str
    detected_language: str = "en"
    translation_applied: bool = False
    translation_provider: str = "none"  # google_cloud_translation | gemini_multilingual | none
    error_note: str | None = None


class _GeminiTranslationSchema(BaseModel):
    detected_language: str = Field(min_length=2, max_length=24)
    canonical_english_text: str = Field(min_length=1, max_length=4000)


@dataclass(frozen=True)
class SemanticCandidate:
    id: int
    code: str
    name: str
    similarity: float
    provider: str  # gemini_embeddings | lexical_fallback


def detect_script_language_hint(text: str) -> str:
    """Detect non-ASCII Indic scripts cleanly before outbound calls."""
    if re.search(r"[\u0980-\u09FF]", text):
        return "as"  # Assamese / Bengali script (relevant to Brahmaputra basin)
    if re.search(r"[\u0900-\u0963\u0966-\u097F]", text):
        return "hi"  # Devanagari (Hindi / Marathi), ignoring shared danda punctuation
    if re.search(r"[\u0C00-\u0C7F]", text):
        return "te"  # Telugu
    return "en"


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (norm_a * norm_b)))


def _lexical_similarity(a: str, b: str) -> float:
    tokens_a = {t for t in re.findall(r"[a-z0-9]{3,}", a.lower())}
    tokens_b = {t for t in re.findall(r"[a-z0-9]{3,}", b.lower())}
    if not tokens_a or not tokens_b:
        return 0.0
    inter = len(tokens_a & tokens_b)
    union = len(tokens_a | tokens_b)
    return round(inter / max(1, union), 4)


class GoogleTranslationService:
    """
    Multilingual normalization adapter:
    1) Uses Google Cloud Translation v2 REST API when GOOGLE_TRANSLATE_API_KEY is configured.
    2) Falls back to Gemini Multilingual structured translation when GEMINI_API_KEY is configured.
    3) Otherwise preserves the original report safely with explicit provenance.
    """

    def __init__(self, gemini_gateway: Any | None = None) -> None:
        self._gateway = gemini_gateway

    def normalize_report(self, text: str) -> MultilingualNormalizationResult:
        settings = get_settings()
        lang_hint = detect_script_language_hint(text)

        # Fast-path pure ASCII English text without incurring unnecessary translation API cost
        if lang_hint == "en" and text.isascii():
            return MultilingualNormalizationResult(
                original_text=text,
                canonical_english_text=text,
                detected_language="en",
                translation_applied=False,
                translation_provider="none",
            )

        if settings.translate_configured:
            try:
                with httpx.Client(timeout=8.0) as client:
                    resp = client.post(
                        GOOGLE_TRANSLATE_V2_URL,
                        params={"key": settings.google_translate_api_key},
                        json={"q": text, "target": "en", "format": "text"},
                    )
                    resp.raise_for_status()
                    data = resp.json()
                trans = data["data"]["translations"][0]
                translated = str(trans["translatedText"]).strip()
                detected = str(trans.get("detectedSourceLanguage") or lang_hint).lower()
                return MultilingualNormalizationResult(
                    original_text=text,
                    canonical_english_text=translated or text,
                    detected_language=detected,
                    translation_applied=detected != "en",
                    translation_provider="google_cloud_translation",
                )
            except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
                log_operational_event(
                    "google_cloud_translation_failed",
                    error=redact_secrets(f"{type(exc).__name__}: {exc}")[:200],
                )

        if settings.gemini_configured and self._gateway is not None:
            try:
                prompt = (
                    "Detect the language ISO code (e.g., en, hi, te, as, bn) of this emergency field report "
                    "and translate it accurately into canonical English while preserving all place names, numbers, "
                    f"and commodity units.\n\nReport:\n{text}"
                )
                client = self._gateway._build_client(settings.gemini_api_key)
                parsed, _mode = self._gateway._call_structured(
                    client, settings.gemini_model, prompt, _GeminiTranslationSchema
                )
                return MultilingualNormalizationResult(
                    original_text=text,
                    canonical_english_text=parsed.canonical_english_text,
                    detected_language=parsed.detected_language.lower(),
                    translation_applied=parsed.detected_language.lower() != "en",
                    translation_provider="gemini_multilingual",
                )
            except (RuntimeError, ValueError, OSError) as exc:
                return MultilingualNormalizationResult(
                    original_text=text,
                    canonical_english_text=text,
                    detected_language=lang_hint,
                    translation_applied=False,
                    translation_provider="none",
                    error_note=redact_secrets(str(exc))[:200],
                )

        return MultilingualNormalizationResult(
            original_text=text,
            canonical_english_text=text,
            detected_language=lang_hint,
            translation_applied=False,
            translation_provider="none",
            error_note="Non-ASCII script detected without translation key; processed original text directly.",
        )


class GoogleSemanticMatcher:
    """
    Uses Google Gemini Embeddings (`gemini-embedding-001`) with a deterministic
    lexical Jaccard fallback to rank ambiguous relief centres and detect
    potential duplicate incidents without overriding human confirmation.
    """

    def __init__(self, client_factory: Callable[[str, int], Any] | None = None) -> None:
        self._client_factory = client_factory
        self._vector_cache: dict[str, list[float]] = {}

    def _build_embedding_client(self, api_key: str, timeout_ms: int) -> Any:
        if self._client_factory is not None:
            return self._client_factory(api_key, timeout_ms)
        from google import genai  # type: ignore
        from google.genai import types  # type: ignore

        return genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=timeout_ms))

    def _fetch_missing_vectors(self, missing_texts: list[str], model: str, api_key: str, timeout_seconds: float) -> list[list[float]] | None:
        try:
            timeout_ms = max(1000, int(timeout_seconds * 1000))
            client = self._build_embedding_client(api_key, timeout_ms)
            res = client.models.embed_content(model=model, contents=missing_texts)
            embs = getattr(res, "embeddings", None) or []
            if len(embs) != len(missing_texts):
                return None
            vecs = [list(getattr(emb_obj, "values", None) or []) for emb_obj in embs]
            return vecs if all(vecs) else None
        except (RuntimeError, ValueError, TypeError, AttributeError, OSError) as exc:
            log_operational_event(
                "gemini_embedding_fallback",
                error=redact_secrets(f"{type(exc).__name__}: {exc}")[:180],
            )
            return None

    def _embed_batch(self, texts: list[str]) -> tuple[list[list[float]] | None, str]:
        settings = get_settings()
        if not settings.gemini_configured or not texts:
            return None, "lexical_fallback"

        missing_indices: list[tuple[int, str]] = []
        missing_texts: list[str] = []
        results: list[list[float] | None] = [None] * len(texts)
        for idx, txt in enumerate(texts):
            key = hashlib.sha256(f"{settings.gemini_embedding_model}:{txt}".encode()).hexdigest()
            cached = self._vector_cache.get(key)
            if cached is not None:
                results[idx] = cached
            else:
                missing_indices.append((idx, key))
                missing_texts.append(txt)

        if missing_texts:
            fetched = self._fetch_missing_vectors(
                missing_texts,
                settings.gemini_embedding_model,
                settings.gemini_api_key,
                settings.gemini_timeout_seconds,
            )
            if fetched is None:
                return None, "lexical_fallback"
            for (orig_idx, key), vec in zip(missing_indices, fetched, strict=True):
                if len(self._vector_cache) < 512:
                    self._vector_cache[key] = vec
                results[orig_idx] = vec

        final_vecs = [v for v in results if v is not None]
        if len(final_vecs) != len(texts):
            return None, "lexical_fallback"
        return final_vecs, "gemini_embeddings"

    def rank_candidates(
        self,
        query_text: str,
        items: list[tuple[int, str, str, str]],  # (id, code, name, searchable_text)
        *,
        min_score: float = 0.25,
        limit: int = 3,
    ) -> list[SemanticCandidate]:
        if not query_text.strip() or not items:
            return []

        texts = [query_text] + [row[3] for row in items]
        vecs, provider = self._embed_batch(texts)

        scored: list[SemanticCandidate] = []
        if vecs is not None:
            q_vec = vecs[0]
            for (eid, code, name, _txt), vec in zip(items, vecs[1:], strict=True):
                sim = round(_cosine_similarity(q_vec, vec), 4)
                if sim >= min_score:
                    scored.append(SemanticCandidate(id=eid, code=code, name=name, similarity=sim, provider=provider))
        else:
            for eid, code, name, searchable in items:
                sim = _lexical_similarity(query_text, searchable)
                if sim >= min_score:
                    scored.append(SemanticCandidate(id=eid, code=code, name=name, similarity=sim, provider="lexical_fallback"))

        scored.sort(key=lambda c: c.similarity, reverse=True)
        return scored[:limit]
