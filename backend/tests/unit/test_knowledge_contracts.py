"""Unit tests for Phase 4.0a knowledge domain contracts, validation, and boundaries."""

from __future__ import annotations

import sys
import uuid
from datetime import UTC, datetime, timedelta
from types import MappingProxyType

import pytest

from nexa_ai.core.exceptions import ValidationError
from nexa_ai.core.models import discover_models
from nexa_ai.knowledge.contracts import (
    EvidenceInput,
    KnowledgeEntitySpec,
    freeze_metadata,
    normalize_aliases,
    normalize_entity_type,
    normalize_knowledge_description,
    normalize_knowledge_name,
    normalize_knowledge_slug,
    validate_confidence,
    validate_content_hash,
    validate_knowledge_metadata,
    validate_object_target,
    validate_source_uri,
    validate_temporal_bounds,
)

pytestmark = pytest.mark.unit


def test_slug_name_entity_type_and_description_validation() -> None:
    assert normalize_knowledge_slug("  Domain-Concept-1 ") == "domain-concept-1"
    assert normalize_knowledge_name("  Knowledge Graph  ") == "Knowledge Graph"
    assert normalize_entity_type("  Concept_Type-1 ") == "concept_type-1"
    assert normalize_knowledge_description("  Details  ") == "Details"
    assert normalize_knowledge_description(None) == ""

    for bad_slug in ("", "   ", "-leading", "trailing-", "double--hyphen", "has space", "bad_char"):
        with pytest.raises(ValidationError):
            normalize_knowledge_slug(bad_slug)

    for bad_control in ("abc\x00def", "abc\ndef", "abc\rdef", "abc\tdef"):
        with pytest.raises(ValidationError):
            normalize_knowledge_name(bad_control)

    # Lone UTF-16 surrogates must be rejected cleanly.
    with pytest.raises(ValidationError):
        normalize_knowledge_name("bad\ud800surrogate")
    with pytest.raises(ValidationError):
        normalize_knowledge_description("bad\udfffsurrogate")


def test_aliases_deduplication_and_limits() -> None:
    assert normalize_aliases(["AI", "ai", "Artificial Intelligence"]) == (
        "AI",
        "Artificial Intelligence",
    )
    with pytest.raises(ValidationError):
        normalize_aliases("not-a-sequence")  # type: ignore[arg-type]


def test_metadata_validation_freezing_and_surrogate_rejection() -> None:
    meta = validate_knowledge_metadata(
        {"source": "seed", "literal_escape": r"\u0000", "nested": [1, 2]}
    )
    assert meta["literal_escape"] == r"\u0000"

    frozen = freeze_metadata(meta)
    assert isinstance(frozen, MappingProxyType)
    assert isinstance(frozen["nested"], tuple)
    with pytest.raises(TypeError):
        frozen["source"] = "mutated"  # type: ignore[index]

    for bad_meta in (
        {"nul": "a\x00b"},
        {"a\x00b": "ok"},
        {"surr": "bad\ud800"},
        {"bad\udfff": "ok"},
        {"nan": float("nan")},
        {"inf": float("inf")},
        {"d1": {"d2": {"d3": {"d4": {"d5": {"d6": 1}}}}}},
    ):
        with pytest.raises(ValidationError):
            validate_knowledge_metadata(bad_meta)


def test_object_target_mutual_exclusion_and_datatypes() -> None:
    eid = uuid.uuid4()
    assert validate_object_target(
        object_entity_id=eid,
        object_value=None,
        object_datatype=None,
    ) == (eid, None, None)

    assert validate_object_target(
        object_entity_id=None,
        object_value=" 42.5 ",
        object_datatype="number",
    ) == (None, "42.5", "number")

    assert validate_object_target(
        object_entity_id=None,
        object_value="TRUE",
        object_datatype="boolean",
    ) == (None, "true", "boolean")

    assert validate_object_target(
        object_entity_id=None,
        object_value="2026-12-13T10:00:00Z",
        object_datatype="datetime",
    ) == (None, "2026-12-13T10:00:00Z", "datetime")

    assert validate_object_target(
        object_entity_id=None,
        object_value='{"k": 1}',
        object_datatype="json",
    ) == (None, '{"k": 1}', "json")

    with pytest.raises(ValidationError):
        validate_object_target(
            object_entity_id=eid,
            object_value="x",
            object_datatype="string",
        )
    with pytest.raises(ValidationError):
        validate_object_target(
            object_entity_id=None,
            object_value=None,
            object_datatype=None,
        )
    with pytest.raises(ValidationError):
        validate_object_target(
            object_entity_id=None,
            object_value="NaN",
            object_datatype="number",
        )
    with pytest.raises(ValidationError):
        validate_object_target(
            object_entity_id=None,
            object_value="2026-12-13T10:00:00",
            object_datatype="datetime",
        )


def test_confidence_temporal_bounds_uri_hash_and_evidence_input() -> None:
    assert validate_confidence(0.75) == 0.75
    with pytest.raises(ValidationError):
        validate_confidence(True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        validate_confidence(1.5)

    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    t1 = t0 + timedelta(days=1)
    assert validate_temporal_bounds(t0, t1) == (t0, t1)
    with pytest.raises(ValidationError):
        validate_temporal_bounds(t1, t0)
    with pytest.raises(ValidationError):
        validate_temporal_bounds(datetime(2026, 1, 1), None)

    assert validate_source_uri("https://example.org/spec") == "https://example.org/spec"
    with pytest.raises(ValidationError):
        validate_source_uri("javascript:alert(1)")

    digest = "a" * 64
    assert validate_content_hash(digest.upper()) == digest
    with pytest.raises(ValidationError):
        validate_content_hash("not-a-sha256")

    ev = EvidenceInput(source_id=uuid.uuid4(), excerpt="  Fact excerpt  ", locator=" p.1 ")
    assert ev.excerpt == "Fact excerpt"
    assert ev.locator == "p.1"

    spec = KnowledgeEntitySpec(
        id=uuid.uuid4(),
        scope="system",
        owner_id=None,
        slug="concept",
        name="Concept",
        entity_type="concept",
        description="",
        aliases=(),
        metadata={"a": [1]},
        status="active",
        version=1,
        deleted_at=None,
        created_at=t0,
        updated_at=t0,
    )
    assert isinstance(spec.metadata, MappingProxyType)


def test_knowledge_module_architectural_boundaries_and_model_discovery() -> None:
    discovered = discover_models()
    assert "nexa_ai.knowledge.models" in discovered

    # Importing nexa_ai.knowledge must never pull in inference, agents, or communication.
    for forbidden_prefix in (
        "nexa_ai.inference",
        "nexa_ai.agents",
        "nexa_ai.communication",
    ):
        knowledge_modules = [
            name for name in sys.modules if name.startswith("nexa_ai.knowledge")
        ]
        assert knowledge_modules
        # Verify none of the knowledge submodules directly reference forbidden modules.
        for mod_name in knowledge_modules:
            mod = sys.modules[mod_name]
            mod_dict = getattr(mod, "__dict__", {})
            for val in mod_dict.values():
                val_mod = getattr(val, "__module__", "")
                assert not val_mod.startswith(forbidden_prefix), (
                    f"{mod_name} unexpectedly references {val_mod}"
                )
