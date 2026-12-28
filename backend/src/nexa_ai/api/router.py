"""Top-level API router aggregating versioned route modules."""

from fastapi import APIRouter

from nexa_ai.api.v1.agents import router as v1_agents_router
from nexa_ai.api.v1.auth import router as v1_auth_router
from nexa_ai.api.v1.conversations import router as v1_conversations_router
from nexa_ai.api.v1.health import router as v1_health_router
from nexa_ai.api.v1.knowledge import router as v1_knowledge_router
from nexa_ai.api.v1.knowledge_autonomous import router as v1_knowledge_autonomous_router
from nexa_ai.api.v1.knowledge_rules import router as v1_knowledge_rules_router
from nexa_ai.api.v1.memory import router as v1_memory_router
from nexa_ai.api.v1.tools import router as v1_tools_router
from nexa_ai.api.v1.users import router as v1_users_router

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(v1_health_router)
api_router.include_router(v1_auth_router)
api_router.include_router(v1_users_router)
api_router.include_router(v1_agents_router)
api_router.include_router(v1_conversations_router)
api_router.include_router(v1_knowledge_autonomous_router)
api_router.include_router(v1_knowledge_router)
api_router.include_router(v1_knowledge_rules_router)
api_router.include_router(v1_memory_router)
api_router.include_router(v1_tools_router)
