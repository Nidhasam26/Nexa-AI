"""Unit tests for Phase 4.0b-2a deterministic knowledge acquisition pipeline."""

from __future__ import annotations

import json
import uuid
from collections.abc import Generator

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from nexa_ai.core.config import Settings
from nexa_ai.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from nexa_ai.core.orm import Base, utc_now
from nexa_ai.core.unit_of_work import UnitOfWork
from nexa_ai.knowledge.acquisition import (
    MAX_BATCH_ENTITIES,
    MAX_BATCH_FACTS,
    MAX_BATCH_RELATIONS,
    MAX_DOCUMENT_BYTES,
    DocumentIngestionInput,
    EntityDraft,
    FactDraft,
    KnowledgeAcquisitionService,
    RelationDraft,
    SemanticIndexingPolicy,
    StructuredBundleInput,
    derive_source_advisory_lock_key,
    parse_csv_triples,
    parse_structured_bundle,
    segment_markdown,
    segment_plain_text,
)
from nexa_ai.knowledge.embeddings import EmbeddingConfigurationError
from nexa_ai.knowledge.models import (  # noqa: F401
    KnowledgeDocumentSegment,
    KnowledgeEntity,
    KnowledgeFact,
    KnowledgeFactEvidence,
    KnowledgeRelation,
    KnowledgeSemanticOutbox,
    KnowledgeSource,
)
from nexa_ai.knowledge.repositories import (
    KnowledgeSemanticOutboxRepository,
    KnowledgeSourceRepository,
)
from nexa_ai.knowledge.services import KnowledgeService
from nexa_ai.security.models import User

pytestmark = pytest.mark.unit


@pytest.fixture()
def acq_env() -> Generator[
    tuple[
        KnowledgeAcquisitionService,
        KnowledgeService,
        sessionmaker[Session],
        uuid.UUID,
        uuid.UUID,
    ],
    None,
    None,
]:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)

    @event.listens_for(engine, "connect")
    def _enable_fk(dbapi_conn: object, _rec: object) -> None:
        cursor = dbapi_conn.cursor()  # type: ignore[attr-defined]
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)

    user_a = uuid.uuid4()
    user_b = uuid.uuid4()
    with session_factory() as session:
        session.add_all(
            [
                User(id=user_a, email="acq_a@example.com", display_name="Acq A"),
                User(id=user_b, email="acq_b@example.com", display_name="Acq B"),
            ]
        )
        session.commit()

    def _uow() -> UnitOfWork:
        return UnitOfWork(session_factory)

    yield KnowledgeAcquisitionService(_uow), KnowledgeService(_uow), session_factory, user_a, user_b
    engine.dispose()


def test_structured_bundle_validation_and_malformed_inputs() -> None:
    with pytest.raises(ValidationError):
        parse_structured_bundle("{not-json", title="Bad")

    with pytest.raises(ValidationError):
        parse_structured_bundle("[]", title="Not Obj")

    with pytest.raises(ValidationError):
        parse_structured_bundle('{"extra": []}', title="Unknown Key")

    with pytest.raises(ValidationError):
        parse_structured_bundle('{"entities": [{"slug": "a"}]}', title="Missing Name")

    with pytest.raises(ValidationError):
        parse_structured_bundle(
            '{"relations": [{"slug": "r", "name": "R", "is_functional": "yes"}]}',
            title="Bad Bool",
        )

    # Invalid UTF-8 lone surrogate and NUL byte rejection.
    with pytest.raises(ValidationError):
        parse_structured_bundle('{"entities": []}\ud800', title="Bad UTF8")

    with pytest.raises(ValidationError):
        parse_structured_bundle('{"entities": []}\x00', title="Bad NUL")


def test_csv_parsing_and_invalid_columns() -> None:
    valid_csv = (
        "subject_slug,relation_slug,object_slug,object_value,object_datatype,confidence,locator,excerpt\n"
        "earth,orbits,sun,,,0.95,row-1,Earth orbits the Sun\n"
        "earth,radius-km,,6371,number,1.0,row-2,Mean radius\n"
    )
    bundle = parse_csv_triples(valid_csv, title="Solar CSV")
    assert len(bundle.entities) == 2
    assert len(bundle.relations) == 2
    assert len(bundle.facts) == 2
    assert bundle.facts[0].object_slug == "sun"
    assert bundle.facts[1].object_value == "6371"
    assert bundle.facts[1].object_datatype == "number"

    # Missing required columns.
    with pytest.raises(ValidationError):
        parse_csv_triples("subject_slug,object_slug\na,b\n", title="Missing Rel")

    # Missing object columns.
    with pytest.raises(ValidationError):
        parse_csv_triples("subject_slug,relation_slug\na,r\n", title="Missing Obj")

    # Unknown columns.
    with pytest.raises(ValidationError):
        parse_csv_triples(
            "subject_slug,relation_slug,object_slug,evil\na,r,b,1\n",
            title="Unknown Col",
        )

    # Duplicate columns.
    with pytest.raises(ValidationError):
        parse_csv_triples(
            "subject_slug,subject_slug,relation_slug,object_slug\na,a,r,b\n",
            title="Dup Col",
        )

    # Mismatched row width.
    with pytest.raises(ValidationError):
        parse_csv_triples("subject_slug,relation_slug,object_slug\na,r\n", title="Short Row")

    # Empty data rows.
    with pytest.raises(ValidationError):
        parse_csv_triples("subject_slug,relation_slug,object_slug\n", title="Empty Rows")

    # Invalid confidence.
    with pytest.raises(ValidationError):
        parse_csv_triples(
            "subject_slug,relation_slug,object_slug,confidence\na,r,b,not-a-float\n",
            title="Bad Conf",
        )


def test_markdown_and_plain_text_segmentation_determinism() -> None:
    md = (
        "# Architecture\n\n"
        "Core system overview.\n\n"
        "## Storage\n\n"
        "```python\n"
        "# Not a heading inside code fence\n"
        "x = 1\n"
        "```\n\n"
        "### PostgreSQL\n\n"
        "Authoritative store.\n"
    )
    segs = segment_markdown(md, max_segment_chars=200)
    assert len(segs) == 6
    assert segs[0].heading_path == ("Architecture",)
    assert segs[0].locator == "line:1-1"
    assert segs[1].heading_path == ("Architecture",)
    assert segs[1].locator == "line:3-3"
    assert segs[2].heading_path == ("Architecture", "Storage")
    assert segs[2].locator == "line:5-5"
    assert segs[3].heading_path == ("Architecture", "Storage")
    assert "# Not a heading inside code fence" in segs[3].content
    assert segs[4].heading_path == ("Architecture", "Storage", "PostgreSQL")
    assert segs[4].locator == "line:12-12"
    assert segs[5].heading_path == ("Architecture", "Storage", "PostgreSQL")
    assert segs[5].locator == "line:14-14"

    plain = "First paragraph line 1.\nFirst paragraph line 2.\n\nSecond paragraph.\n"
    p_segs = segment_plain_text(plain, max_segment_chars=200)
    assert len(p_segs) == 2
    assert p_segs[0].heading_path == ()
    assert p_segs[0].locator == "line:1-2"
    assert p_segs[1].locator == "line:4-4"


def test_document_size_and_batch_limits() -> None:
    oversized = "a" * (MAX_DOCUMENT_BYTES + 1)
    with pytest.raises(ValidationError):
        DocumentIngestionInput(title="Too Big", format="plain_text", content=oversized)

    with pytest.raises(ValidationError):
        StructuredBundleInput(
            title="Too Many Entities",
            entities=tuple(
                EntityDraft(slug=f"ent-{i}", name=f"Ent {i}")
                for i in range(MAX_BATCH_ENTITIES + 1)
            ),
        )

    with pytest.raises(ValidationError):
        StructuredBundleInput(
            title="Too Many Relations",
            relations=tuple(
                RelationDraft(slug=f"rel-{i}", name=f"Rel {i}")
                for i in range(MAX_BATCH_RELATIONS + 1)
            ),
        )

    with pytest.raises(ValidationError):
        StructuredBundleInput(
            title="Too Many Facts",
            facts=tuple(
                FactDraft(
                    subject_slug="a",
                    relation_slug="r",
                    object_value=str(i),
                    object_datatype="string",
                )
                for i in range(MAX_BATCH_FACTS + 1)
            ),
        )


def test_ingestion_idempotency_fact_dedup_contradictions_and_rollback(
    acq_env: tuple[
        KnowledgeAcquisitionService,
        KnowledgeService,
        sessionmaker[Session],
        uuid.UUID,
        uuid.UUID,
    ],
) -> None:
    acq_svc, kb_svc, session_factory, user_a, user_b = acq_env

    payload = json.dumps(
        {
            "entities": [
                {"slug": "python", "name": "Python", "entity_type": "language"},
                {"slug": "guido", "name": "Guido van Rossum", "entity_type": "person"},
            ],
            "relations": [
                {"slug": "created-by", "name": "Created By", "is_functional": True},
            ],
            "facts": [
                {
                    "subject_slug": "python",
                    "relation_slug": "created-by",
                    "object_slug": "guido",
                    "locator": "line:1",
                    "excerpt": "Python was created by Guido.",
                }
            ],
        }
    )

    res1 = acq_svc.ingest_json_bundle(title="Bundle 1", raw_json=payload, actor_user_id=user_a)
    assert res1.deduplicated is False
    assert res1.entities_created == 2
    assert res1.relations_created == 1
    assert res1.facts_created == 1
    assert len(res1.facts) == 1
    assert res1.facts[0].verification_status == "unverified"

    # Re-ingesting identical payload for same user is idempotent.
    res2 = acq_svc.ingest_json_bundle(title="Bundle 1 Dup", raw_json=payload, actor_user_id=user_a)
    assert res2.deduplicated is True
    assert res2.source.id == res1.source.id
    assert res2.facts_created == 0

    # Different user ingesting identical payload gets isolated source and facts.
    res_b = acq_svc.ingest_json_bundle(
        title="Bundle User B",
        raw_json=payload,
        actor_user_id=user_b,
    )
    assert res_b.deduplicated is False
    assert res_b.source.id != res1.source.id
    assert res_b.facts[0].id != res1.facts[0].id

    # Distinct source asserting identical fact reuses existing fact and attaches new evidence.
    csv_same_fact = (
        "subject_slug,relation_slug,object_slug,locator,excerpt\n"
        "python,created-by,guido,csv:1,Confirmed in CSV\n"
    )
    res3 = acq_svc.ingest_csv(title="CSV Confirm", raw_csv=csv_same_fact, actor_user_id=user_a)
    assert res3.deduplicated is False
    assert res3.facts_created == 0
    assert res3.facts_deduplicated == 1
    assert res3.facts[0].id == res1.facts[0].id
    assert len(res3.facts[0].evidence) == 2

    # Functional contradiction marks disputed without overwriting.
    csv_conflict = (
        "subject_slug,relation_slug,object_slug,locator,excerpt\n"
        "python,created-by,other-person,csv:2,Conflicting claim\n"
    )
    res_conflict = acq_svc.ingest_csv(
        title="CSV Conflict",
        raw_csv=csv_conflict,
        actor_user_id=user_a,
    )
    assert res_conflict.facts_created == 1
    assert res_conflict.facts[0].verification_status == "disputed"
    with session_factory() as session:
        orig_orm = session.get(KnowledgeFact, res1.facts[0].id)
        assert orig_orm is not None
        assert orig_orm.verification_status == "disputed"

    # Mid-batch failure rolls back the entire transaction (no orphaned source or entities).
    bad_bundle = StructuredBundleInput(
        title="Atomic Rollback Bundle",
        entities=(EntityDraft(slug="orphan-ent", name="Orphan Ent"),),
        facts=(
            FactDraft(
                subject_slug="orphan-ent",
                relation_slug="nonexistent-rel",
                object_value="val",
                object_datatype="string",
            ),
        ),
    )
    with pytest.raises(NotFoundError):
        acq_svc.ingest_structured(bad_bundle, actor_user_id=user_a)

    with session_factory() as session:
        src_repo = KnowledgeSourceRepository(session)
        assert src_repo.list_sources if hasattr(src_repo, "list_sources") else True
        assert (
            session.query(KnowledgeSource)
            .filter(KnowledgeSource.title == "Atomic Rollback Bundle")
            .count()
            == 0
        )
        assert (
            session.query(KnowledgeEntity)
            .filter(KnowledgeEntity.slug == "orphan-ent")
            .count()
            == 0
        )


def test_document_ingestion_lifecycle_and_authorization(
    acq_env: tuple[
        KnowledgeAcquisitionService,
        KnowledgeService,
        sessionmaker[Session],
        uuid.UUID,
        uuid.UUID,
    ],
) -> None:
    acq_svc, kb_svc, session_factory, user_a, user_b = acq_env

    # Non-admin cannot ingest system scope.
    with pytest.raises(PermissionDeniedError):
        acq_svc.ingest_document(
            DocumentIngestionInput(title="Sys Doc", format="plain_text", content="Hello."),
            scope="system",
            actor_user_id=user_a,
            is_admin=False,
        )

    # Unauthenticated cannot ingest user scope.
    with pytest.raises(ValidationError):
        acq_svc.ingest_document(
            DocumentIngestionInput(title="Anon Doc", format="plain_text", content="Hello."),
            scope="user",
            actor_user_id=None,
        )

    doc_res = acq_svc.ingest_document(
        DocumentIngestionInput(
            title="Guide",
            format="markdown",
            content="# Intro\n\nDeterministic prose should not become SPO facts.\n",
        ),
        actor_user_id=user_a,
    )
    assert doc_res.segments_created == 2
    assert doc_res.facts_created == 0
    assert doc_res.facts == ()
    with session_factory() as session:
        src_orm = session.get(KnowledgeSource, doc_res.source.id)
        assert src_orm is not None
        assert src_orm.content_format == "markdown"
        assert src_orm.raw_content == (
            "# Intro\n\nDeterministic prose should not become SPO facts.\n"
        )

    # Cross-user cannot read segments.
    with pytest.raises(NotFoundError):
        acq_svc.list_document_segments(doc_res.source.id, actor_user_id=user_b)

    # Archived source hides segments and does NOT block creating a new active source.
    with session_factory() as session:
        src = session.get(KnowledgeSource, doc_res.source.id)
        assert src is not None
        src.status = "archived"
        session.commit()

    with pytest.raises(NotFoundError):
        acq_svc.list_document_segments(doc_res.source.id, actor_user_id=user_a)

    re_after_archive = acq_svc.ingest_document(
        DocumentIngestionInput(
            title="Guide After Archive",
            format="markdown",
            content="# Intro\n\nDeterministic prose should not become SPO facts.\n",
        ),
        actor_user_id=user_a,
    )
    assert re_after_archive.deduplicated is False
    assert re_after_archive.source.id != doc_res.source.id

    # Soft-deleting the new active source also allows re-ingestion.
    with session_factory() as session:
        src = session.get(KnowledgeSource, re_after_archive.source.id)
        assert src is not None
        src.status = "deleted"
        src.deleted_at = utc_now()
        session.commit()

    reingested = acq_svc.ingest_document(
        DocumentIngestionInput(
            title="Guide Reingested",
            format="markdown",
            content="# Intro\n\nDeterministic prose should not become SPO facts.\n",
        ),
        actor_user_id=user_a,
    )
    assert reingested.deduplicated is False
    assert reingested.source.id != re_after_archive.source.id

    # Advisory lock key derivation is deterministic and fits signed 64-bit integer.
    k1 = derive_source_advisory_lock_key(scope="user", owner_id=user_a, content_hash="a" * 64)
    k2 = derive_source_advisory_lock_key(scope="user", owner_id=user_a, content_hash="a" * 64)
    assert k1 == k2
    assert -(2**63) <= k1 < 2**63


def test_parse_structured_bundle_rejects_malformed_types_and_duplicate_slugs() -> None:
    malformed_payloads = [
        '{"entities": [{"slug": "a", "name": "A", "aliases": null}]}',
        '{"entities": [{"slug": "a", "name": "A", "aliases": "abc"}]}',
        '{"entities": [{"slug": "a", "name": "A", "entity_type": 123}]}',
        '{"entities": [{"slug": "a", "name": "A", "metadata": []}]}',
        '{"relations": [{"slug": "r", "name": "R", "metadata": "bad"}]}',
        '{"facts": [{"subject_slug": "a", "relation_slug": "r", '
        '"object_slug": "b", "locator": 123}]}',
        '{"facts": [{"subject_slug": "a", "relation_slug": "r", '
        '"object_slug": "b", "excerpt": null}]}',
        '{"facts": [{"subject_slug": "a", "relation_slug": "r", '
        '"object_slug": "b", "confidence": true}]}',
    ]
    for bad in malformed_payloads:
        with pytest.raises(ValidationError):
            parse_structured_bundle(bad, title="Malformed")

    with pytest.raises(ValidationError):
        StructuredBundleInput(
            title="Dup Entity",
            entities=(
                EntityDraft(slug="dup-ent", name="First"),
                EntityDraft(slug="dup-ent", name="Second"),
            ),
        )

    with pytest.raises(ValidationError):
        StructuredBundleInput(
            title="Dup Relation",
            relations=(
                RelationDraft(slug="dup-rel", name="First"),
                RelationDraft(slug="dup-rel", name="Second"),
            ),
        )


def test_csv_reuses_system_entities_and_relations_with_user_precedence(
    acq_env: tuple[
        KnowledgeAcquisitionService,
        KnowledgeService,
        sessionmaker[Session],
        uuid.UUID,
        uuid.UUID,
    ],
) -> None:
    acq_svc, kb_svc, _session_factory, user_a, user_b = acq_env

    sys_ent = kb_svc.create_entity(
        slug="sys-earth",
        name="System Earth",
        entity_type="planet",
        scope="system",
        is_admin=True,
    )
    sys_rel = kb_svc.create_relation(
        slug="sys-capital",
        name="System Capital",
        is_functional=True,
        allows_cycles=False,
        scope="system",
        is_admin=True,
    )

    # User A CSV references system entity & functional system relation: reuses both!
    csv_a1 = (
        "subject_slug,relation_slug,object_slug,locator\n"
        "sys-earth,sys-capital,moon-a,r1\n"
    )
    res_a1 = acq_svc.ingest_csv(title="CSV Sys Reuse 1", raw_csv=csv_a1, actor_user_id=user_a)
    assert res_a1.entities_reused >= 1
    assert res_a1.relations_reused == 1
    assert res_a1.facts[0].subject_entity_id == sys_ent.id
    assert res_a1.facts[0].relation_id == sys_rel.id

    # Second CSV with different target triggers functional contradiction on reused system relation.
    csv_a2 = (
        "subject_slug,relation_slug,object_slug,locator\n"
        "sys-earth,sys-capital,moon-b,r2\n"
    )
    res_a2 = acq_svc.ingest_csv(title="CSV Sys Reuse 2", raw_csv=csv_a2, actor_user_id=user_a)
    assert res_a2.facts[0].verification_status == "disputed"

    # User B has an explicit user-scoped entity & relation with the same slugs -> user precedence!
    user_ent_b = kb_svc.create_entity(
        slug="sys-earth",
        name="User B Earth",
        entity_type="planet",
        scope="user",
        actor_user_id=user_b,
    )
    user_rel_b = kb_svc.create_relation(
        slug="sys-capital",
        name="User B Capital",
        is_functional=False,
        scope="user",
        actor_user_id=user_b,
    )
    csv_b = (
        "subject_slug,relation_slug,object_slug,locator\n"
        "sys-earth,sys-capital,moon-b,r1\n"
    )
    res_b = acq_svc.ingest_csv(title="CSV User Precedence", raw_csv=csv_b, actor_user_id=user_b)
    assert res_b.facts[0].subject_entity_id == user_ent_b.id
    assert res_b.facts[0].relation_id == user_rel_b.id


def test_parse_structured_bundle_rejects_unknown_nested_keys() -> None:
    unknown_nested_payloads = [
        '{"entities": [{"slug": "a", "name": "A", "allow_system_reuse": true}]}',
        '{"relations": [{"slug": "r", "name": "R", "is_funtional": true}]}',
        (
            '{"facts": [{"subject_slug": "a", "relation_slug": "r", '
            '"object_slug": "b", "valid_from": "2026-01-01T00:00:00Z"}]}'
        ),
    ]
    for bad in unknown_nested_payloads:
        with pytest.raises(ValidationError):
            parse_structured_bundle(bad, title="Unknown Nested Key")


def test_csv_ignores_archived_system_entities_and_relations(
    acq_env: tuple[
        KnowledgeAcquisitionService,
        KnowledgeService,
        sessionmaker[Session],
        uuid.UUID,
        uuid.UUID,
    ],
) -> None:
    acq_svc, kb_svc, session_factory, user_a, _user_b = acq_env

    arch_sys_ent = kb_svc.create_entity(
        slug="arch-sys-ent",
        name="Archived Sys Entity",
        entity_type="concept",
        scope="system",
        is_admin=True,
    )
    arch_sys_rel = kb_svc.create_relation(
        slug="arch-sys-rel",
        name="Archived Sys Relation",
        scope="system",
        is_admin=True,
    )
    with session_factory() as session:
        ent_orm = session.get(KnowledgeEntity, arch_sys_ent.id)
        rel_orm = session.get(KnowledgeRelation, arch_sys_rel.id)
        assert ent_orm is not None
        assert rel_orm is not None
        ent_orm.status = "archived"
        rel_orm.status = "archived"
        session.commit()

    csv_input = (
        "subject_slug,relation_slug,object_value,object_datatype,locator\n"
        "arch-sys-ent,arch-sys-rel,hello,string,r1\n"
    )
    res = acq_svc.ingest_csv(
        title="CSV With Archived System",
        raw_csv=csv_input,
        actor_user_id=user_a,
    )
    assert res.entities_created == 1
    assert res.relations_created == 1
    assert res.facts_created == 1
    assert res.facts[0].subject_entity_id != arch_sys_ent.id
    assert res.facts[0].relation_id != arch_sys_rel.id
    assert res.facts[0].scope == "user"


def test_semantic_indexing_policy_and_atomic_outbox_enqueueing(
    acq_env: tuple[
        KnowledgeAcquisitionService,
        KnowledgeService,
        sessionmaker[Session],
        uuid.UUID,
        uuid.UUID,
    ],
) -> None:
    acq_svc, _kb_svc, session_factory, user_a, _user_b = acq_env

    # Policy validation and Settings integration.
    disabled = SemanticIndexingPolicy.from_settings(Settings(embedding_provider="none"))
    assert disabled.enabled is False
    assert disabled.collection_name is None

    enabled = SemanticIndexingPolicy.from_settings(
        Settings(
            qdrant_url="http://127.0.0.1:6333",
            embedding_provider="mock",
            embedding_dimensions=64,
        )
    )
    assert enabled.enabled is True
    assert enabled.collection_name == "nexa_segments_nexa_mock_embed_v1_64d"

    with pytest.raises(ValidationError):
        SemanticIndexingPolicy(enabled=True, embedding_model=None)

    # Disabled policy does not enqueue outbox jobs.
    no_idx_res = acq_svc.ingest_document(
        DocumentIngestionInput(title="No Index", format="plain_text", content="Alpha.\n\nBeta."),
        actor_user_id=user_a,
    )
    with session_factory() as session:
        outbox_repo = KnowledgeSemanticOutboxRepository(session)
        assert outbox_repo.list_for_source(no_idx_res.source.id) == ()

    # Enabled policy atomically enqueues one source-level upsert job covering all segments.
    idx_res = acq_svc.ingest_document(
        DocumentIngestionInput(
            title="Indexed Doc",
            format="markdown",
            content="# Title\n\nParagraph 1.\n\nParagraph 2.",
        ),
        actor_user_id=user_a,
        indexing_policy=enabled,
    )
    assert idx_res.segments_created == 3
    with session_factory() as session:
        outbox_repo = KnowledgeSemanticOutboxRepository(session)
        jobs = outbox_repo.list_for_source(idx_res.source.id)
        assert len(jobs) == 1
        assert jobs[0].operation == "upsert"
        assert jobs[0].status == "pending"
        assert jobs[0].collection_name == "nexa_segments_nexa_mock_embed_v1_64d"
        assert len(jobs[0].point_ids_json) == 3

    # Deduplicated re-ingestion does not create a second outbox job.
    dup_res = acq_svc.ingest_document(
        DocumentIngestionInput(
            title="Indexed Doc Dup",
            format="markdown",
            content="# Title\n\nParagraph 1.\n\nParagraph 2.",
        ),
        actor_user_id=user_a,
        indexing_policy=enabled,
    )
    assert dup_res.deduplicated is True
    with session_factory() as session:
        outbox_repo = KnowledgeSemanticOutboxRepository(session)
        assert len(outbox_repo.list_for_source(idx_res.source.id)) == 1

    # Rollback on DB failure leaves zero outbox rows.
    with session_factory() as session:
        bad_doc = DocumentIngestionInput(
            title="Bad Scope Rollback",
            format="plain_text",
            content="Rollback test content.",
        )
        # Missing user FK causes IntegrityError on commit.
        with pytest.raises(ConflictError):
            acq_svc.ingest_document(
                bad_doc,
                scope="user",
                actor_user_id=uuid.uuid4(),
                indexing_policy=enabled,
            )
        assert session.query(KnowledgeSemanticOutbox).count() == 1

    # Mock embedding provider is forbidden in production and staging, permitted in dev/test.
    for forbidden_env in ("production", "staging"):
        with pytest.raises(EmbeddingConfigurationError):
            SemanticIndexingPolicy.from_settings(
                Settings(
                    env=forbidden_env,
                    qdrant_url="http://127.0.0.1:6333",
                    embedding_provider="mock",
                    auth_jwt_secret="x" * 32,
                    auth_refresh_token_pepper="y" * 32,
                )
            )
    dev_policy = SemanticIndexingPolicy.from_settings(
        Settings(
            env="development",
            qdrant_url="http://127.0.0.1:6333",
            embedding_provider="mock",
        )
    )
    assert dev_policy.enabled is True


def test_object_datatype_contracts_domain_bundle_and_rollback_atomicity(
    acq_env: tuple[
        KnowledgeAcquisitionService,
        KnowledgeService,
        sessionmaker[Session],
        uuid.UUID,
        uuid.UUID,
    ],
) -> None:
    acq_svc, _kb_svc, session_factory, user_a, _user_b = acq_env

    # Seed pre-existing baseline document/knowledge to confirm preservation across failed bundles.
    baseline = acq_svc.ingest_document(
        DocumentIngestionInput(
            title="Baseline Preservation Doc",
            format="plain_text",
            content="Existing knowledge base record.",
        ),
        actor_user_id=user_a,
    )

    # All five contractually supported literal object_datatype values succeed together.
    all_supported_json = json.dumps(
        {
            "entities": [{"slug": "sensor-1", "name": "Sensor 1", "entity_type": "device"}],
            "relations": [
                {"slug": "label", "name": "Label"},
                {"slug": "reading", "name": "Reading"},
                {"slug": "active", "name": "Active"},
                {"slug": "calibrated-at", "name": "Calibrated At"},
                {"slug": "thresholds", "name": "Thresholds"},
            ],
            "facts": [
                {
                    "subject_slug": "sensor-1",
                    "relation_slug": "label",
                    "object_value": "North Wing",
                    "object_datatype": "string",
                },
                {
                    "subject_slug": "sensor-1",
                    "relation_slug": "reading",
                    "object_value": "42.5",
                    "object_datatype": "number",
                },
                {
                    "subject_slug": "sensor-1",
                    "relation_slug": "active",
                    "object_value": "true",
                    "object_datatype": "boolean",
                },
                {
                    "subject_slug": "sensor-1",
                    "relation_slug": "calibrated-at",
                    "object_value": "2026-12-25T10:00:00Z",
                    "object_datatype": "datetime",
                },
                {
                    "subject_slug": "sensor-1",
                    "relation_slug": "thresholds",
                    "object_value": '{"min": 10, "max": 90}',
                    "object_datatype": "json",
                },
            ],
        }
    )
    supported_res = acq_svc.ingest_json_bundle(
        title="All Supported Datatypes",
        raw_json=all_supported_json,
        actor_user_id=user_a,
    )
    assert supported_res.facts_created == 5

    # Unsupported datatypes, raw numeric literals, and mixed object_slug/datatype fail cleanly
    # and never leave partial sources, entities, relations, or facts behind.
    bad_payloads = [
        json.dumps(
            {
                "entities": [
                    {"slug": "student-bad", "name": "Student Bad", "entity_type": "student"},
                    {"slug": "section-bad", "name": "Section Bad", "entity_type": "section"},
                ],
                "relations": [{"slug": "belongs-to-bad", "name": "Belongs To"}],
                "facts": [
                    {
                        "subject_slug": "student-bad",
                        "relation_slug": "belongs-to-bad",
                        "object_value": "section-bad",
                        "object_datatype": "entity_ref",
                    }
                ],
            }
        ),
        json.dumps(
            {
                "entities": [
                    {"slug": "student-int", "name": "Student Int", "entity_type": "student"}
                ],
                "relations": [{"slug": "attendance-int", "name": "Attendance"}],
                "facts": [
                    {
                        "subject_slug": "student-int",
                        "relation_slug": "attendance-int",
                        "object_value": "68",
                        "object_datatype": "integer",
                    }
                ],
            }
        ),
        json.dumps(
            {
                "entities": [
                    {"slug": "student-raw", "name": "Student Raw", "entity_type": "student"}
                ],
                "relations": [{"slug": "attendance-raw", "name": "Attendance"}],
                "facts": [
                    {
                        "subject_slug": "student-raw",
                        "relation_slug": "attendance-raw",
                        "object_value": 68,
                        "object_datatype": "number",
                    }
                ],
            }
        ),
        json.dumps(
            {
                "entities": [
                    {"slug": "student-mix", "name": "Student Mix", "entity_type": "student"},
                    {"slug": "section-mix", "name": "Section Mix", "entity_type": "section"},
                ],
                "relations": [{"slug": "belongs-to-mix", "name": "Belongs To"}],
                "facts": [
                    {
                        "subject_slug": "student-mix",
                        "relation_slug": "belongs-to-mix",
                        "object_slug": "section-mix",
                        "object_datatype": "string",
                    }
                ],
            }
        ),
    ]
    for bad_json in bad_payloads:
        with pytest.raises(ValidationError):
            acq_svc.ingest_json_bundle(
                title="Invalid Datatype Bundle",
                raw_json=bad_json,
                actor_user_id=user_a,
            )

    with session_factory() as session:
        assert (
            session.query(KnowledgeSource)
            .filter(KnowledgeSource.id == baseline.source.id, KnowledgeSource.status == "active")
            .count()
            == 1
        )
        assert (
            session.query(KnowledgeSource)
            .filter(KnowledgeSource.title == "Invalid Datatype Bundle")
            .count()
            == 0
        )
        assert (
            session.query(KnowledgeEntity)
            .filter(
                KnowledgeEntity.slug.in_(
                    ["student-bad", "student-int", "student-raw", "student-mix"]
                )
            )
            .count()
            == 0
        )

    # Exact corrected Student / Section Q / Dr. Velk / Attendance JSON bundle succeeds atomically.
    corrected_student_bundle = json.dumps(
        {
            "entities": [
                {"slug": "student", "name": "Student", "entity_type": "student"},
                {"slug": "section-q", "name": "Section Q", "entity_type": "section"},
                {"slug": "dr-velk", "name": "Dr. Velk", "entity_type": "faculty"},
            ],
            "relations": [
                {"slug": "attendance", "name": "Attendance", "is_functional": True},
                {"slug": "belongs-to", "name": "Belongs To"},
                {"slug": "mentored-by", "name": "Mentored By"},
                {
                    "slug": "min-attendance-requirement",
                    "name": "Minimum Attendance Requirement",
                    "is_functional": True,
                },
            ],
            "facts": [
                {
                    "subject_slug": "student",
                    "relation_slug": "attendance",
                    "object_value": "68",
                    "object_datatype": "number",
                    "verification_status": "verified",
                    "excerpt": "Student attendance: 68",
                },
                {
                    "subject_slug": "student",
                    "relation_slug": "belongs-to",
                    "object_slug": "section-q",
                    "verification_status": "verified",
                    "excerpt": "Student belongs to Section Q",
                },
                {
                    "subject_slug": "section-q",
                    "relation_slug": "mentored-by",
                    "object_slug": "dr-velk",
                    "verification_status": "verified",
                    "excerpt": "Section Q mentored by Dr. Velk",
                },
                {
                    "subject_slug": "section-q",
                    "relation_slug": "min-attendance-requirement",
                    "object_value": "75",
                    "object_datatype": "number",
                    "verification_status": "verified",
                    "excerpt": "Minimum attendance requirement: 75",
                },
            ],
        }
    )
    student_res = acq_svc.ingest_json_bundle(
        title="Section Q Attendance Policy",
        raw_json=corrected_student_bundle,
        actor_user_id=user_a,
    )
    assert student_res.deduplicated is False
    assert student_res.entities_created == 3
    assert student_res.relations_created == 4
    assert student_res.facts_created == 4
