"""Live external research integration tests against Wikimedia + arXiv public APIs.

Runs real TLS HTTP requests against public research providers (`public_web`)
and verifies SSRF protection and live URL extraction without mocking external results.
"""

from __future__ import annotations

import os

import pytest

from nexa_ai.core.config import Settings
from nexa_ai.core.exceptions import ValidationError
from nexa_ai.research import (
    PublicWebSearchBackend,
    ResearchIntelligenceService,
    create_research_search_backend,
    validate_public_research_url,
)

pytestmark = pytest.mark.integration


def _skip_if_offline_sandbox() -> None:
    if os.environ.get("NEXA_SKIP_LIVE_RESEARCH", "").strip() == "1":
        pytest.skip("NEXA_SKIP_LIVE_RESEARCH=1 set; skipping live external web checks.")


@pytest.mark.anyio
async def test_live_public_web_search_wikimedia_arxiv_fetch_and_ssrf_guard() -> None:
    """Verify real multi-domain search retrieval, comparison, page fetch, and SSRF guard."""
    _skip_if_offline_sandbox()

    backend = create_research_search_backend(
        Settings.model_construct(
            research_enabled=True,
            research_search_provider="public_web",
            research_timeout_seconds=10.0,
        )
    )
    assert isinstance(backend, PublicWebSearchBackend)
    svc = ResearchIntelligenceService(
        enabled=True,
        search_backend=backend,
        timeout_seconds=10.0,
        max_sources=4,
    )
    try:
        result = await svc.research_turn(
            "Compare retrieval augmented generation and distributed consensus",
            depth="deep",
        )
        assert result.enabled is True
        assert result.status == "researched"
        assert len(result.sources) >= 2
        domains = {hit.domain for hit in result.sources}
        assert "en.wikipedia.org" in domains
        assert "arxiv.org" in domains

        # Live fetch of an actual Wikimedia page returned by search
        wiki_hit = next(h for h in result.sources if h.domain == "en.wikipedia.org")
        fetched = await svc.fetch_public_url(wiki_hit.url)
        assert fetched.domain == "en.wikipedia.org"
        assert len(fetched.snippet) >= 20

        # Real SSRF blocking remains strict on loopback & cloud metadata IPs
        for bad_url in (
            "http://127.0.0.1:8000/health",
            "http://169.254.169.254/latest/meta-data/",
        ):
            with pytest.raises(ValidationError):
                validate_public_research_url(bad_url)
    finally:
        await backend.aclose()
