"""API tests for health, system module metadata, correlation IDs, and error envelopes."""

import httpx
import pytest
from fastapi import Depends, FastAPI
from sqlalchemy.orm import Session

from nexa_ai.api.dependencies import get_db_session
from nexa_ai.core.exceptions import NotFoundError

pytestmark = pytest.mark.api


async def test_health_endpoint_returns_honest_component_status(
    async_client: httpx.AsyncClient,
) -> None:
    response = await async_client.get(
        "/api/v1/health",
        headers={"X-Request-ID": "trace-abc-001"},
    )
    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "trace-abc-001"

    data = response.json()
    assert data["status"] == "ok"
    assert data["service"] == "Nexa-AI-Test"
    assert data["environment"] == "testing"
    assert data["uptime_seconds"] >= 0.0

    components = {item["name"]: item for item in data["components"]}
    assert components["postgresql"]["state"] == "not_configured"
    assert components["qdrant"]["state"] == "not_configured"


async def test_system_modules_endpoint_lists_all_14_modules(
    async_client: httpx.AsyncClient,
) -> None:
    response = await async_client.get("/api/v1/system/modules")
    assert response.status_code == 200
    assert "X-Request-ID" in response.headers

    data = response.json()
    assert data["architecture"] == "modular-monolith"
    assert data["total_modules"] == 14
    assert data["active_modules"] == 14
    assert data["scaffolded_modules"] == 0
    assert len(data["modules"]) == 14
    active_names = {m["name"] for m in data["modules"] if m["status"] == "active"}
    assert active_names == {
        "agents",
        "api",
        "communication",
        "core",
        "execution",
        "inference",
        "intelligence",
        "knowledge",
        "memory",
        "monitoring",
        "reflection",
        "research",
        "security",
        "tools",
    }


async def test_nexa_error_handler_returns_structured_envelope(
    app: FastAPI,
    async_client: httpx.AsyncClient,
) -> None:
    @app.get("/api/v1/_test-not-found")
    async def _raise_not_found() -> None:
        raise NotFoundError("Resource not found", details={"resource": "agent"})

    response = await async_client.get(
        "/api/v1/_test-not-found",
        headers={"X-Request-ID": "trace-404"},
    )
    assert response.status_code == 404
    assert response.headers["X-Request-ID"] == "trace-404"

    body = response.json()
    assert body["request_id"] == "trace-404"
    assert body["error"]["code"] == "not_found"
    assert body["error"]["message"] == "Resource not found"
    assert body["error"]["details"] == {"resource": "agent"}


async def test_unknown_route_and_invalid_method_return_structured_errors(
    async_client: httpx.AsyncClient,
) -> None:
    not_found = await async_client.get(
        "/api/v1/does-not-exist",
        headers={"X-Request-ID": "trace-missing-route"},
    )
    assert not_found.status_code == 404
    assert not_found.headers["X-Request-ID"] == "trace-missing-route"
    assert not_found.json() == {
        "error": {"code": "not_found", "message": "Not Found", "details": {}},
        "request_id": "trace-missing-route",
    }

    bad_method = await async_client.post("/api/v1/health")
    assert bad_method.status_code == 405
    assert bad_method.json()["error"]["code"] == "method_not_allowed"
    assert bad_method.json()["request_id"] == bad_method.headers["X-Request-ID"]


async def test_unsafe_request_id_header_is_replaced(
    async_client: httpx.AsyncClient,
) -> None:
    unsafe_value = "bad id with spaces and <script>"
    response = await async_client.get(
        "/api/v1/health",
        headers={"X-Request-ID": unsafe_value},
    )
    assert response.status_code == 200
    assert response.headers["X-Request-ID"] != unsafe_value
    assert len(response.headers["X-Request-ID"]) == 36


async def test_readiness_endpoint_returns_503_when_database_not_configured(
    async_client: httpx.AsyncClient,
) -> None:
    response = await async_client.get(
        "/api/v1/health/ready",
        headers={"X-Request-ID": "trace-ready-503"},
    )
    assert response.status_code == 503
    assert response.headers["X-Request-ID"] == "trace-ready-503"
    body = response.json()
    assert body["request_id"] == "trace-ready-503"
    assert body["error"]["code"] == "service_unavailable"
    assert body["error"]["details"]["database_state"] == "not_configured"


async def test_db_session_dependency_returns_503_when_unconfigured(
    app: FastAPI,
    async_client: httpx.AsyncClient,
) -> None:
    @app.get("/api/v1/_test-db-dep")
    async def _use_db(session: Session = Depends(get_db_session)) -> dict[str, bool]:  # noqa: B008
        return {"ok": session is not None}

    response = await async_client.get("/api/v1/_test-db-dep")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "service_unavailable"
