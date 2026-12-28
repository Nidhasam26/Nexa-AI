"""SSRF-guarded external web search provider adapters (Tavily & Brave Search)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import TYPE_CHECKING, Any, Final, Literal
from urllib.parse import quote, urlparse

import httpx

from nexa_ai.core.exceptions import ConfigurationError
from nexa_ai.core.text import sanitize_prompt_text as _sanitize_text
from nexa_ai.research.safety import MAX_FETCH_BYTES, extract_clean_text_from_html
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
DEFAULT_WIKIMEDIA_BASE_URL: Final[str] = "https://en.wikipedia.org/w/api.php"
DEFAULT_ARXIV_BASE_URL: Final[str] = "https://export.arxiv.org/api/query"
_PUBLIC_RESEARCH_USER_AGENT: Final[str] = "NEXA-AI-ResearchBot/1.0 (+https://nexa-ai.local)"
_XML_DTD_RE: Final[re.Pattern[str]] = re.compile(r"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)

SearchProviderName = Literal["none", "tavily", "brave", "public_web"]


async def _execute_with_retry(
    provider: str,
    fn: Callable[[], AbstractAsyncContextManager[httpx.Response]],
) -> tuple[int, bytes]:
    """Stream up to MAX_FETCH_BYTES with 1 transient retry on 502/503/504 or transport error."""
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            async with fn() as response:
                if response.status_code in {502, 503, 504} and attempt == 0:
                    await asyncio.sleep(0.2)
                    continue
                if response.status_code != 200:
                    return response.status_code, b""
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes(chunk_size=16384):
                    if not chunk:
                        continue
                    remaining = MAX_FETCH_BYTES - total
                    if remaining <= 0:
                        break
                    if len(chunk) > remaining:
                        chunks.append(chunk[:remaining])
                        break
                    chunks.append(chunk)
                    total += len(chunk)
                return response.status_code, b"".join(chunks)
        except httpx.TimeoutException as exc:
            last_exc = exc
            if attempt == 0:
                await asyncio.sleep(0.2)
                continue
            raise TimeoutError(f"{provider} search request timed out.") from exc
        except httpx.HTTPError as exc:
            last_exc = exc
            if attempt == 0:
                await asyncio.sleep(0.2)
                continue
            raise SearchBackendError("search_backend_error", provider=provider) from exc

    raise SearchBackendError("search_backend_error", provider=provider) from last_exc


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
    published_at: str | None = None,
    source_provider: str = "",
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
    safe_pub = (
        _sanitize_text(published_at.strip(), max_chars=32)
        if isinstance(published_at, str) and published_at.strip()
        else None
    )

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
            published_at=safe_pub,
            relevance_score=min(1.0, max(0.0, float(score))),
            source_provider=source_provider[:32],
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
            trust_env=False,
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
        status_code, raw_bytes = await _execute_with_retry(
            self.provider_name,
            lambda: self._client.stream(
                "POST",
                self._base_url,
                json=payload,
                headers=headers,
                follow_redirects=False,
                timeout=self._timeout_seconds,
            ),
        )

        _raise_for_search_status(self.provider_name, status_code)

        try:
            data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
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
            raw_pub = item.get("published_date")
            normalized = _normalize_search_hit(
                raw_url=item.get("url"),
                raw_title=item.get("title"),
                raw_snippet=item.get("content") or item.get("snippet"),
                score=score_val,
                published_at=raw_pub if isinstance(raw_pub, str) else None,
                source_provider=self.provider_name,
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
            trust_env=False,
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
        status_code, raw_bytes = await _execute_with_retry(
            self.provider_name,
            lambda: self._client.stream(
                "GET",
                self._base_url,
                params=params,
                headers=headers,
                follow_redirects=False,
                timeout=self._timeout_seconds,
            ),
        )

        _raise_for_search_status(self.provider_name, status_code)

        try:
            data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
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
            raw_age = item.get("page_age")
            normalized = _normalize_search_hit(
                raw_url=item.get("url"),
                raw_title=item.get("title"),
                raw_snippet=item.get("description") or item.get("snippet"),
                score=max(0.0, 1.0 - idx * 0.05),
                published_at=raw_age if isinstance(raw_age, str) else None,
                source_provider=self.provider_name,
            )
            if normalized is not None:
                scored.append(normalized)
        return _rank_hits(scored, limit=bounded_limit)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


def _build_public_search_terms(query: str) -> str:
    """Distill natural-language research prompts into focused keywords for public search APIs."""
    stop = {
        "research",
        "latest",
        "developments",
        "prepare",
        "concise",
        "report",
        "compare",
        "multiple",
        "independent",
        "sources",
        "summarize",
        "their",
        "agreements",
        "disagreements",
        "topic",
        "where",
        "credible",
        "disagree",
        "identify",
        "explain",
        "with",
        "citations",
        "about",
        "using",
        "real",
        "external",
        "current",
        "technical",
        "what",
        "when",
        "does",
        "that",
        "this",
        "from",
        "please",
    }
    words = [
        tok
        for tok in re.findall(r"[A-Za-z0-9_-]{2,32}", query)
        if tok.lower() not in stop
    ]
    cleaned = " ".join(words[:10]).strip()
    return cleaned or _sanitize_text(query, max_chars=200).strip()


class PublicWebSearchBackend:
    """Keyless public multi-source search querying Wikimedia & arXiv APIs over TLS."""

    provider_name = "public_web"

    def __init__(
        self,
        *,
        wikimedia_base_url: str = DEFAULT_WIKIMEDIA_BASE_URL,
        arxiv_base_url: str = DEFAULT_ARXIV_BASE_URL,
        timeout_seconds: float = 5.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._wikimedia_url = _validate_search_base_url(wikimedia_base_url)
        self._arxiv_url = _validate_search_base_url(arxiv_base_url)
        self._timeout_seconds = max(0.5, min(30.0, float(timeout_seconds)))
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout_seconds),
            trust_env=False,
            headers={"User-Agent": _PUBLIC_RESEARCH_USER_AGENT},
        )

    def __repr__(self) -> str:
        return (
            f"PublicWebSearchBackend(wikimedia={self._wikimedia_url!r}, "
            f"arxiv={self._arxiv_url!r})"
        )

    async def _query_wikimedia(
        self,
        search_terms: str,
        *,
        limit: int,
    ) -> list[tuple[float, int, ResearchSourceHit]]:
        params = {
            "action": "query",
            "generator": "search",
            "gsrsearch": search_terms,
            "gsrlimit": str(limit),
            "prop": "info|extracts",
            "inprop": "url",
            "exintro": "1",
            "explaintext": "1",
            "exchars": "500",
            "format": "json",
            "formatversion": "2",
        }
        status_code, raw_bytes = await _execute_with_retry(
            f"{self.provider_name}:wikimedia",
            lambda: self._client.stream(
                "GET",
                self._wikimedia_url,
                params=params,
                headers={"User-Agent": _PUBLIC_RESEARCH_USER_AGENT, "Accept": "application/json"},
                follow_redirects=False,
                timeout=self._timeout_seconds,
            ),
        )
        _raise_for_search_status(f"{self.provider_name}:wikimedia", status_code)
        try:
            data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        except ValueError as exc:
            raise SearchBackendError(
                "search_backend_error", provider=f"{self.provider_name}:wikimedia"
            ) from exc
        pages = (data.get("query") or {}).get("pages") if isinstance(data, dict) else None
        if not isinstance(pages, list):
            return []
        out: list[tuple[float, int, ResearchSourceHit]] = []
        ordered = sorted(
            [p for p in pages if isinstance(p, dict)],
            key=lambda item: int(item.get("index", 999))
            if isinstance(item.get("index"), int)
            else 999,
        )
        for idx, page in enumerate(ordered[:limit]):
            title = str(page.get("title") or "").strip()
            fullurl = page.get("fullurl") or (
                f"https://en.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}" if title else ""
            )
            extract = page.get("extract") or ""
            touched = page.get("touched") if isinstance(page.get("touched"), str) else None
            norm = _normalize_search_hit(
                raw_url=fullurl,
                raw_title=f"{title} — Wikipedia" if title else fullurl,
                raw_snippet=extract,
                score=max(0.2, 0.95 - idx * 0.08),
                published_at=touched[:10] if touched and len(touched) >= 10 else None,
                source_provider="wikimedia",
            )
            if norm is not None:
                out.append(norm)
        return out

    async def _query_arxiv(
        self,
        search_terms: str,
        *,
        limit: int,
    ) -> list[tuple[float, int, ResearchSourceHit]]:
        params = {
            "search_query": f"all:{search_terms[:180]}",
            "start": "0",
            "max_results": str(limit),
            "sortBy": "relevance",
        }
        status_code, raw_bytes = await _execute_with_retry(
            f"{self.provider_name}:arxiv",
            lambda: self._client.stream(
                "GET",
                self._arxiv_url,
                params=params,
                headers={"User-Agent": _PUBLIC_RESEARCH_USER_AGENT},
                follow_redirects=False,
                timeout=self._timeout_seconds,
            ),
        )
        _raise_for_search_status(f"{self.provider_name}:arxiv", status_code)
        raw_xml = raw_bytes.decode("utf-8", errors="replace")[:MAX_FETCH_BYTES]
        if _XML_DTD_RE.search(raw_xml):
            raise SearchBackendError("search_backend_error", provider=f"{self.provider_name}:arxiv")
        try:
            root = ET.fromstring(raw_xml)
        except ET.ParseError as exc:
            raise SearchBackendError(
                "search_backend_error", provider=f"{self.provider_name}:arxiv"
            ) from exc

        atom_ns = "{http://www.w3.org/2005/Atom}"
        out: list[tuple[float, int, ResearchSourceHit]] = []
        entries = root.findall(f"{atom_ns}entry")
        for idx, entry in enumerate(entries[:limit]):
            raw_id = (entry.findtext(f"{atom_ns}id") or "").strip()
            raw_title = (entry.findtext(f"{atom_ns}title") or "").strip()
            raw_summary = (entry.findtext(f"{atom_ns}summary") or "").strip()
            raw_pub = (entry.findtext(f"{atom_ns}published") or "").strip()
            if not raw_id or not raw_title:
                continue
            if raw_id.startswith("http://arxiv.org/"):
                raw_id = "https://" + raw_id[len("http://") :]
            norm = _normalize_search_hit(
                raw_url=raw_id,
                raw_title=f"{raw_title} (arXiv)",
                raw_snippet=raw_summary,
                score=max(0.2, 0.90 - idx * 0.08),
                published_at=raw_pub[:10] if len(raw_pub) >= 10 else None,
                source_provider="arxiv",
            )
            if norm is not None:
                out.append(norm)
        return out

    async def search(self, query: str, *, limit: int) -> tuple[ResearchSourceHit, ...]:
        search_terms = _build_public_search_terms(query)
        if not search_terms or limit <= 0:
            return ()
        bounded_limit = max(1, min(10, int(limit)))
        per_source = max(1, min(4, (bounded_limit + 1) // 2))

        wiki_res, arxiv_res = await asyncio.gather(
            self._query_wikimedia(search_terms, limit=per_source),
            self._query_arxiv(search_terms, limit=per_source),
            return_exceptions=True,
        )
        scored: list[tuple[float, int, ResearchSourceHit]] = []
        errors: list[Exception] = []
        for sub_res in (wiki_res, arxiv_res):
            if isinstance(sub_res, BaseException):
                if isinstance(sub_res, Exception):
                    errors.append(sub_res)
            else:
                scored.extend(sub_res)
        if not scored and errors:
            raise errors[0]
        return _rank_hits(scored, limit=bounded_limit)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


def create_research_search_backend(settings: Settings) -> ResearchSearchBackend | None:
    """Instantiate the configured external web-search backend or return None."""
    if not settings.research_enabled or settings.research_search_provider == "none":
        return None

    if settings.research_search_provider == "public_web":
        return PublicWebSearchBackend(
            timeout_seconds=settings.research_timeout_seconds,
        )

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
    "DEFAULT_ARXIV_BASE_URL",
    "DEFAULT_BRAVE_BASE_URL",
    "DEFAULT_TAVILY_BASE_URL",
    "DEFAULT_WIKIMEDIA_BASE_URL",
    "BraveSearchBackend",
    "PublicWebSearchBackend",
    "SearchProviderName",
    "TavilySearchBackend",
    "create_research_search_backend",
    "create_research_service",
]
