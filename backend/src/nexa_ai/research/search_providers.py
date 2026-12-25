"""SSRF-guarded external web search provider adapters (Tavily & Brave Search)."""

from __future__ import annotations

import hashlib
import logging
from typing import TYPE_CHECKING, Any, Final, Literal
from urllib.parse import urlparse

import httpx

from nexa_ai.core.exceptions import ConfigurationError
from nexa_ai.core.text import sanitize_prompt_text as _sanitize_text
from nexa_ai.research.safety import extract_clean_text_from_html
from nexa_ai.research.service import (
    ReliabilityTier,
    ResearchIntelligenceService,
    ResearchSearchBackend,
    ResearchSourceHit,
    SearchBackendError,
)

if TYPE_CHECKING:
    from nexa_ai.core.config import Settings

logger = logging.getLogger("nexa_ai.research.search_providers")

DEFAULT_TAVILY_BASE_URL: Final[str] = "https://api.tavily.com/search"
DEFAULT_BRAVE_BASE_URL: Final[str] = "https://api.search.brave.com/res/v1/web/search"

SearchProviderName = Literal["none", "tavily", "brave"]


def _validate_search_base_url(raw_url: str) -> str:
    cleaned = raw_url.strip().rstrip("/")
    if not cleaned.startswith(("https://", "http://")):
        raise ConfigurationError(
            "Research search base URL must start with https:// or http://."
        )
    return cleaned


def _normalize_search_hit(
    *,
    raw_url: Any,
    raw_title: Any,
    raw_snippet: Any,
    score: float,
) -> tuple[float, int, ResearchSourceHit] | None:
    if not isinstance(raw_url, str) or not raw_url.strip():
        return None
    clean_url = raw_url.strip()[:1024]
    if any(
        ord(ch) < 32 or ord(ch) == 127 or ch.isspace() or ch in "<>\"'`"
        for ch in clean_url
    ):
        return None
    parsed = urlparse(clean_url)
    if parsed.scheme.lower() not in {"http", "https"}:
        return None
    if parsed.username or parsed.password:
        return None
    domain = (parsed.hostname or "").lower()
    if not domain:
        return None

    title_str = raw_title if isinstance(raw_title, str) else ""
    snippet_str = raw_snippet if isinstance(raw_snippet, str) else ""

    extracted_head, clean_title_body = extract_clean_text_from_html(
        title_str,
        content_type="text/html",
        max_title_chars=160,
        max_excerpt_chars=160,
    )
    _t2, clean_snippet = extract_clean_text_from_html(
        snippet_str,
        content_type="text/html",
        max_title_chars=160,
        max_excerpt_chars=600,
    )
    safe_title = (
        _sanitize_text(clean_title_body or extracted_head or domain, max_chars=160) or domain
    )
    safe_snippet = _sanitize_text(
        clean_snippet or safe_title,
        max_chars=600,
    ) or safe_title
    tier: ReliabilityTier = (
        "high" if domain.endswith((".gov", ".edu", ".org")) else "standard"
    )
    tier_rank = 1 if tier == "high" else 0
    content_hash = hashlib.sha256(
        f"{clean_url}\n{safe_title}\n{safe_snippet}".encode("utf-8", errors="replace")
    ).hexdigest()

    return (
        float(score),
        tier_rank,
        ResearchSourceHit(
            title=safe_title,
            url=clean_url,
            domain=domain,
            snippet=safe_snippet,
            content_hash=content_hash,
            reliability_tier=tier,
        ),
    )


def _rank_hits(
    scored: list[tuple[float, int, ResearchSourceHit]],
    *,
    limit: int,
) -> tuple[ResearchSourceHit, ...]:
    scored.sort(key=lambda item: (-item[0], -item[1], item[2].domain, item[2].url))
    return tuple(item[2] for item in scored[:limit])


def _raise_for_search_status(provider: str, status_code: int) -> None:
    if status_code in {401, 403}:
        logger.warning(
            "External search provider rejected credentials",
            extra={"provider": provider, "upstream_status": status_code},
        )
        raise SearchBackendError("search_auth_error", provider=provider)
    if status_code == 429:
        logger.warning(
            "External search provider rate limit exceeded",
            extra={"provider": provider, "upstream_status": status_code},
        )
        raise SearchBackendError("rate_limited", provider=provider)
    if status_code != 200:
        logger.warning(
            "External search provider returned non-200 status",
            extra={"provider": provider, "upstream_status": status_code},
        )
        raise SearchBackendError("search_backend_error", provider=provider)


class TavilySearchBackend:
    """Async Tavily Search REST adapter compatible with ``ResearchSearchBackend``."""

    provider_name = "tavily"

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = DEFAULT_TAVILY_BASE_URL,
        timeout_seconds: float = 5.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        cleaned_key = api_key.strip() if isinstance(api_key, str) else ""
        if not cleaned_key:
            raise ConfigurationError("TavilySearchBackend requires a non-empty API key.")
        self._api_key = cleaned_key
        self._base_url = _validate_search_base_url(base_url)
        self._timeout_seconds = max(0.5, min(30.0, float(timeout_seconds)))
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout_seconds),
        )

    def __repr__(self) -> str:
        return f"TavilySearchBackend(base_url={self._base_url!r})"

    async def search(self, query: str, *, limit: int) -> tuple[ResearchSourceHit, ...]:
        bounded_query = _sanitize_text(query, max_chars=400).strip()
        if not bounded_query or limit <= 0:
            return ()
        bounded_limit = max(1, min(10, int(limit)))
        payload = {
            "query": bounded_query,
            "max_results": bounded_limit,
            "search_depth": "basic",
            "include_answer": False,
            "include_raw_content": False,
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        try:
            response = await self._client.post(
                self._base_url,
                json=payload,
                headers=headers,
                follow_redirects=False,
                timeout=self._timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            raise TimeoutError("Tavily search request timed out.") from exc
        except httpx.HTTPError as exc:
            raise SearchBackendError("search_backend_error", provider=self.provider_name) from exc

        _raise_for_search_status(self.provider_name, response.status_code)

        try:
            data = response.json()
        except ValueError as exc:
            raise SearchBackendError("search_backend_error", provider=self.provider_name) from exc

        raw_results = data.get("results") if isinstance(data, dict) else None
        if not isinstance(raw_results, list):
            return ()

        scored: list[tuple[float, int, ResearchSourceHit]] = []
        for idx, item in enumerate(raw_results):
            if not isinstance(item, dict):
                continue
            raw_score = item.get("score")
            score_val = (
                float(raw_score)
                if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool)
                else max(0.0, 1.0 - idx * 0.05)
            )
            normalized = _normalize_search_hit(
                raw_url=item.get("url"),
                raw_title=item.get("title"),
                raw_snippet=item.get("content") or item.get("snippet"),
                score=score_val,
            )
            if normalized is not None:
                scored.append(normalized)
        return _rank_hits(scored, limit=bounded_limit)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


class BraveSearchBackend:
    """Async Brave Web Search REST adapter compatible with ``ResearchSearchBackend``."""

    provider_name = "brave"

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = DEFAULT_BRAVE_BASE_URL,
        timeout_seconds: float = 5.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        cleaned_key = api_key.strip() if isinstance(api_key, str) else ""
        if not cleaned_key:
            raise ConfigurationError("BraveSearchBackend requires a non-empty API key.")
        self._api_key = cleaned_key
        self._base_url = _validate_search_base_url(base_url)
        self._timeout_seconds = max(0.5, min(30.0, float(timeout_seconds)))
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout_seconds),
        )

    def __repr__(self) -> str:
        return f"BraveSearchBackend(base_url={self._base_url!r})"

    async def search(self, query: str, *, limit: int) -> tuple[ResearchSourceHit, ...]:
        bounded_query = _sanitize_text(query, max_chars=400).strip()
        if not bounded_query or limit <= 0:
            return ()
        bounded_limit = max(1, min(10, int(limit)))
        params = {
            "q": bounded_query,
            "count": str(bounded_limit),
            "safesearch": "moderate",
        }
        headers = {
            "X-Subscription-Token": self._api_key,
            "Accept": "application/json",
        }
        try:
            response = await self._client.get(
                self._base_url,
                params=params,
                headers=headers,
                follow_redirects=False,
                timeout=self._timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            raise TimeoutError("Brave search request timed out.") from exc
        except httpx.HTTPError as exc:
            raise SearchBackendError("search_backend_error", provider=self.provider_name) from exc

        _raise_for_search_status(self.provider_name, response.status_code)

        try:
            data = response.json()
        except ValueError as exc:
            raise SearchBackendError("search_backend_error", provider=self.provider_name) from exc

        web_obj = data.get("web") if isinstance(data, dict) else None
        raw_results = web_obj.get("results") if isinstance(web_obj, dict) else None
        if not isinstance(raw_results, list):
            return ()

        scored: list[tuple[float, int, ResearchSourceHit]] = []
        for idx, item in enumerate(raw_results):
            if not isinstance(item, dict):
                continue
            normalized = _normalize_search_hit(
                raw_url=item.get("url"),
                raw_title=item.get("title"),
                raw_snippet=item.get("description") or item.get("snippet"),
                score=max(0.0, 1.0 - idx * 0.05),
            )
            if normalized is not None:
                scored.append(normalized)
        return _rank_hits(scored, limit=bounded_limit)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


def create_research_search_backend(settings: Settings) -> ResearchSearchBackend | None:
    """Instantiate the configured external web-search backend or return None."""
    if not settings.research_enabled or settings.research_search_provider == "none":
        return None

    raw_key = (
        settings.research_search_api_key.get_secret_value().strip()
        if settings.research_search_api_key is not None
        else ""
    )
    if not raw_key:
        raise ConfigurationError(
            "NEXA_RESEARCH_SEARCH_API_KEY is required when "
            f"NEXA_RESEARCH_SEARCH_PROVIDER='{settings.research_search_provider}'."
        )

    custom_base = (
        settings.research_search_base_url.strip()
        if settings.research_search_base_url and settings.research_search_base_url.strip()
        else None
    )

    if settings.research_search_provider == "tavily":
        return TavilySearchBackend(
            api_key=raw_key,
            base_url=custom_base or DEFAULT_TAVILY_BASE_URL,
            timeout_seconds=settings.research_timeout_seconds,
        )

    if settings.research_search_provider == "brave":
        return BraveSearchBackend(
            api_key=raw_key,
            base_url=custom_base or DEFAULT_BRAVE_BASE_URL,
            timeout_seconds=settings.research_timeout_seconds,
        )

    raise ConfigurationError(
        f"Unsupported research search provider '{settings.research_search_provider}'."
    )


def create_research_service(settings: Settings) -> ResearchIntelligenceService:
    """Construct ``ResearchIntelligenceService`` wired with any configured search backend."""
    backend = create_research_search_backend(settings)
    return ResearchIntelligenceService(
        enabled=settings.research_enabled,
        search_backend=backend,
        timeout_seconds=settings.research_timeout_seconds,
        max_sources=settings.research_max_sources,
    )


__all__ = [
    "DEFAULT_BRAVE_BASE_URL",
    "DEFAULT_TAVILY_BASE_URL",
    "BraveSearchBackend",
    "SearchProviderName",
    "TavilySearchBackend",
    "create_research_search_backend",
    "create_research_service",
]
