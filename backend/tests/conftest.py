"""Shared pytest fixtures for Nexa-AI backend tests."""

from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI

from nexa_ai.core.config import Settings
from nexa_ai.main import create_app


@pytest.fixture
def test_settings() -> Settings:
    """Provide isolated test settings without relying on local `.env` files."""
    return Settings(
        _env_file=None,
        app_name="Nexa-AI-Test",
        env="testing",
        debug=False,
        log_level="INFO",
        log_format="json",
        cors_origins="http://localhost:3000",
        database_url=None,
        qdrant_url=None,
    )


@pytest.fixture
def app(test_settings: Settings) -> FastAPI:
    """Create a fresh FastAPI application instance for testing."""
    return create_app(settings=test_settings)


@pytest.fixture
async def async_client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Provide an async ASGI HTTP client with application lifespan hooks executed."""
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        yield client
