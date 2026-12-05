"""Top-level API router aggregating versioned route modules."""

from fastapi import APIRouter

from nexa_ai.api.v1.health import router as v1_health_router

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(v1_health_router)
