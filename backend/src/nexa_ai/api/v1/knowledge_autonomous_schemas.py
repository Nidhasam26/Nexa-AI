"""Pydantic request and response schemas for Autonomous Knowledge Acquisition API."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from nexa_ai.knowledge.autonomous_service import (
    AutonomousProposalSpec,
    ProposalResolutionAction,
)
from nexa_ai.knowledge.contracts import AcquisitionLifecycleStage, KnowledgeScope


class AutonomousIngestFileRequest(BaseModel):
    """Ingest a supported uploaded file (.pdf, .docx, .xlsx, .csv, .json, .md, .txt)."""

    model_config = ConfigDict(extra="forbid")

    filename: str | None = Field(default=None, max_length=200)
    declared_format: str | None = Field(default=None, max_length=32)
    title: str | None = Field(default=None, max_length=200)
    content_text: str | None = Field(default=None, max_length=1_048_576)
    content_base64: str | None = Field(default=None, max_length=2_800_000)
    conversation_id: uuid.UUID | None = None
    compare_only: bool = False
    auto_persist: bool = True


class AutonomousIngestTextRequest(BaseModel):
    """Ingest natural-language text or policy statements directly."""

    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=200_000)
    title: str | None = Field(default=None, max_length=200)
    conversation_id: uuid.UUID | None = None
    compare_only: bool = False
    auto_persist: bool = True


class ResolveAutonomousProposalRequest(BaseModel):
    """Explicit confirmation, verification, rejection, or conflict-resolution decision."""

    model_config = ConfigDict(extra="forbid")

    action: ProposalResolutionAction
    expected_version: int | None = Field(default=None, ge=1)


class AutonomousProposalResponse(BaseModel):
    """HTTP serialization of an autonomous knowledge acquisition proposal."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    scope: KnowledgeScope
    owner_id: uuid.UUID | None
    source_id: uuid.UUID | None
    conversation_id: uuid.UUID | None
    source_message_id: uuid.UUID | None
    title: str
    input_mode: str
    original_filename: str | None
    original_format: str
    content_hash: str | None
    raw_excerpt: str
    lifecycle_stage: AcquisitionLifecycleStage
    candidates: dict[str, Any]
    epistemic_summary: dict[str, Any]
    persisted_fact_ids: list[str]
    persisted_rule_ids: list[str]
    error_detail: str | None
    version: int
    deduplicated: bool
    consistency_summary: dict[str, Any]
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_spec(cls, spec: AutonomousProposalSpec) -> AutonomousProposalResponse:
        from nexa_ai.knowledge.contracts import thaw_json_value

        return cls(
            id=spec.id,
            scope=spec.scope,
            owner_id=spec.owner_id,
            source_id=spec.source_id,
            conversation_id=spec.conversation_id,
            source_message_id=spec.source_message_id,
            title=spec.title,
            input_mode=spec.input_mode,
            original_filename=spec.original_filename,
            original_format=spec.original_format,
            content_hash=spec.content_hash,
            raw_excerpt=spec.raw_excerpt,
            lifecycle_stage=spec.lifecycle_stage,
            candidates=dict(thaw_json_value(spec.candidates)),
            epistemic_summary=dict(thaw_json_value(spec.epistemic_summary)),
            persisted_fact_ids=list(spec.persisted_fact_ids),
            persisted_rule_ids=list(spec.persisted_rule_ids),
            error_detail=spec.error_detail,
            version=spec.version,
            deduplicated=spec.deduplicated,
            consistency_summary=dict(thaw_json_value(spec.consistency_summary)),
            created_at=spec.created_at,
            updated_at=spec.updated_at,
        )
