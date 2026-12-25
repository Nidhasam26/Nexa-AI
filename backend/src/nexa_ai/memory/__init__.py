"""Nexa-AI Advanced Memory Engine: short-term context and owner-isolated persistent memory."""

from nexa_ai.memory.models import (
    MEMORY_CATEGORY_VALUES,
    MEMORY_PROVENANCE_VALUES,
    MEMORY_STATUS_VALUES,
    MemoryCategory,
    MemoryProvenance,
    MemoryStatus,
    UserMemoryItem,
)
from nexa_ai.memory.safety import (
    MAX_MEMORY_CONTENT_LENGTH,
    MAX_MEMORY_KEY_LENGTH,
    MAX_SHORT_TERM_TOPICS,
    ShortTermContextSummary,
    build_short_term_context,
    normalize_memory_key,
    validate_memory_category,
    validate_memory_provenance,
    validate_safe_memory_content,
)
from nexa_ai.memory.service import (
    MAX_ACTIVE_MEMORIES_PER_USER,
    MAX_MEMORY_PROMPT_CHARS,
    MAX_RETRIEVED_MEMORIES_PER_TURN,
    MemoryProposal,
    MemoryRetrievalResult,
    MemoryService,
    MemorySnippet,
    MemoryWriteResult,
    detect_memory_candidate,
    format_memory_prompt_block,
)

MODULE_STATUS = "active"

__all__ = [
    "MAX_ACTIVE_MEMORIES_PER_USER",
    "MAX_MEMORY_CONTENT_LENGTH",
    "MAX_MEMORY_KEY_LENGTH",
    "MAX_MEMORY_PROMPT_CHARS",
    "MAX_RETRIEVED_MEMORIES_PER_TURN",
    "MAX_SHORT_TERM_TOPICS",
    "MEMORY_CATEGORY_VALUES",
    "MEMORY_PROVENANCE_VALUES",
    "MEMORY_STATUS_VALUES",
    "MODULE_STATUS",
    "MemoryCategory",
    "MemoryProposal",
    "MemoryProvenance",
    "MemoryRetrievalResult",
    "MemoryService",
    "MemorySnippet",
    "MemoryStatus",
    "MemoryWriteResult",
    "ShortTermContextSummary",
    "UserMemoryItem",
    "build_short_term_context",
    "detect_memory_candidate",
    "format_memory_prompt_block",
    "normalize_memory_key",
    "validate_memory_category",
    "validate_memory_provenance",
    "validate_safe_memory_content",
]
