"""Structured knowledge representation, persistence, and provenance module.

Status: Foundation domain and PostgreSQL persistence (Phase 4.0a).
REST API endpoints and rule-based inference are scheduled for subsequent phases.
"""

from nexa_ai.knowledge.contracts import (
    FACT_POLARITY_VALUES,
    KNOWLEDGE_SCOPE_VALUES,
    KNOWLEDGE_STATUS_VALUES,
    OBJECT_DATATYPE_VALUES,
    SOURCE_TYPE_VALUES,
    VERIFICATION_STATUS_VALUES,
    EvidenceInput,
    FactPolarity,
    KnowledgeEntitySpec,
    KnowledgeFactEvidenceSpec,
    KnowledgeFactSpec,
    KnowledgeRelationSpec,
    KnowledgeScope,
    KnowledgeSourceSpec,
    KnowledgeStatus,
    ObjectDatatype,
    SourceType,
    VerificationStatus,
)
from nexa_ai.knowledge.models import (
    KnowledgeEntity,
    KnowledgeFact,
    KnowledgeFactEvidence,
    KnowledgeRelation,
    KnowledgeSource,
)
from nexa_ai.knowledge.repositories import (
    KnowledgeEntityRepository,
    KnowledgeFactRepository,
    KnowledgeRelationRepository,
    KnowledgeSourceRepository,
)
from nexa_ai.knowledge.services import KnowledgeFactPage, KnowledgeService

MODULE_STATUS = "scaffolded"

__all__ = [
    "FACT_POLARITY_VALUES",
    "KNOWLEDGE_SCOPE_VALUES",
    "KNOWLEDGE_STATUS_VALUES",
    "MODULE_STATUS",
    "OBJECT_DATATYPE_VALUES",
    "SOURCE_TYPE_VALUES",
    "VERIFICATION_STATUS_VALUES",
    "EvidenceInput",
    "FactPolarity",
    "KnowledgeEntity",
    "KnowledgeEntityRepository",
    "KnowledgeEntitySpec",
    "KnowledgeFact",
    "KnowledgeFactEvidence",
    "KnowledgeFactEvidenceSpec",
    "KnowledgeFactPage",
    "KnowledgeFactRepository",
    "KnowledgeFactSpec",
    "KnowledgeRelation",
    "KnowledgeRelationRepository",
    "KnowledgeRelationSpec",
    "KnowledgeScope",
    "KnowledgeService",
    "KnowledgeSource",
    "KnowledgeSourceRepository",
    "KnowledgeSourceSpec",
    "KnowledgeStatus",
    "ObjectDatatype",
    "SourceType",
    "VerificationStatus",
]
