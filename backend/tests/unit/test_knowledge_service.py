"""Unit tests for Phase 4.0a KnowledgeService persistence, isolation, cycles, and conflicts."""

from __future__ import annotations

import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from nexa_ai.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from nexa_ai.core.orm import Base, utc_now
from nexa_ai.core.unit_of_work import UnitOfWork
from nexa_ai.knowledge.contracts import EvidenceInput
from nexa_ai.knowledge.models import (  # noqa: F401
    KnowledgeDocumentSegment,
    KnowledgeEntity,
    KnowledgeFact,
    KnowledgeFactEvidence,
    KnowledgeRelation,
    KnowledgeSemanticOutbox,
    KnowledgeSource,
)
from nexa_ai.knowledge.repositories import KnowledgeSemanticOutboxRepository
from nexa_ai.knowledge.services import KnowledgeEntityListPage, KnowledgeService
from nexa_ai.security.models import User

pytestmark = pytest.mark.unit


@pytest.fixture
def knowledge_service_and_users() -> Generator[
    tuple[KnowledgeService, uuid.UUID, uuid.UUID], None, None
]:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fk(dbapi_conn: object, _record: object) -> None:
        cursor = dbapi_conn.cursor()  # type: ignore[attr-defined]
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    session_factory = sessionmaker(
        bind=engine,
        class_=Session,
        expire_on_commit=False,
        autoflush=False,
    )

    user_a = uuid.uuid4()
    user_b = uuid.uuid4()
    with session_factory() as session:
        session.add_all(
            [
                User(
                    id=user_a,
                    email="usera@example.com",
                    display_name="User A",
                    role="user",
                    status="active",
                ),
                User(
                    id=user_b,
                    email="userb@example.com",
                    display_name="User B",
                    role="user",
                    status="active",
                ),
            ]
        )
        session.commit()

    service = KnowledgeService(lambda: UnitOfWork(session_factory=session_factory))
    try:
        yield service, user_a, user_b
    finally:
        engine.dispose()


def test_ownership_isolation_cross_scope_and_anti_enumeration(
    knowledge_service_and_users: tuple[KnowledgeService, uuid.UUID, uuid.UUID],
) -> None:
    svc, user_a, user_b = knowledge_service_and_users

    # Non-admin cannot create system knowledge.
    with pytest.raises(PermissionDeniedError):
        svc.create_entity(
            slug="sys-node",
            name="System Node",
            entity_type="concept",
            scope="system",
            actor_user_id=user_a,
            is_admin=False,
        )

    sys_entity = svc.create_entity(
        slug="sys-node",
        name="System Node",
        entity_type="concept",
        scope="system",
        is_admin=True,
    )
    sys_rel = svc.create_relation(
        slug="related-to",
        name="Related To",
        scope="system",
        is_admin=True,
    )
    sys_src = svc.create_source(
        source_type="system_seed",
        title="System Seed",
        scope="system",
        is_admin=True,
    )

    user_a_entity = svc.create_entity(
        slug="private-a",
        name="Private A",
        entity_type="concept",
        scope="user",
        actor_user_id=user_a,
    )
    user_a_src = svc.create_source(
        source_type="manual",
        title="User A Note",
        scope="user",
        actor_user_id=user_a,
    )

    # User B cannot read or reference User A's private entity or source (anti-enumeration 404).
    with pytest.raises(NotFoundError):
        svc.get_entity(user_a_entity.id, actor_user_id=user_b)

    user_b_entity = svc.create_entity(
        slug="private-b",
        name="Private B",
        entity_type="concept",
        scope="user",
        actor_user_id=user_b,
    )
    with pytest.raises(NotFoundError):
        svc.create_fact(
            subject_entity_id=user_b_entity.id,
            relation_id=sys_rel.id,
            object_entity_id=user_a_entity.id,
            evidence=[EvidenceInput(source_id=sys_src.id)],
            scope="user",
            actor_user_id=user_b,
        )
    with pytest.raises(NotFoundError):
        svc.create_fact(
            subject_entity_id=user_b_entity.id,
            relation_id=sys_rel.id,
            object_value="val",
            object_datatype="string",
            evidence=[EvidenceInput(source_id=user_a_src.id)],
            scope="user",
            actor_user_id=user_b,
        )

    # System fact cannot reference user-owned entities.
    with pytest.raises(ValidationError):
        svc.create_fact(
            subject_entity_id=sys_entity.id,
            relation_id=sys_rel.id,
            object_entity_id=user_a_entity.id,
            evidence=[EvidenceInput(source_id=sys_src.id)],
            scope="system",
            actor_user_id=user_a,
            is_admin=True,
        )

    # User A fact CAN reference system entity + system relation + user A source.
    fact = svc.create_fact(
        subject_entity_id=user_a_entity.id,
        relation_id=sys_rel.id,
        object_entity_id=sys_entity.id,
        evidence=[EvidenceInput(source_id=user_a_src.id, locator="sec-1")],
        scope="user",
        actor_user_id=user_a,
    )
    assert fact.scope == "user"
    assert len(fact.evidence) == 1

    # User B listing facts sees 0 user-A facts.
    page_b = svc.list_facts(actor_user_id=user_b)
    assert page_b.total == 0


def test_provenance_versioning_and_soft_delete(
    knowledge_service_and_users: tuple[KnowledgeService, uuid.UUID, uuid.UUID],
) -> None:
    svc, user_a, _ = knowledge_service_and_users

    e1 = svc.create_entity(
        slug="alpha",
        name="Alpha",
        entity_type="concept",
        scope="user",
        actor_user_id=user_a,
    )
    rel = svc.create_relation(
        slug="has-label",
        name="Has Label",
        scope="user",
        actor_user_id=user_a,
    )
    s1 = svc.create_source(
        source_type="document",
        title="Doc 1",
        scope="user",
        actor_user_id=user_a,
    )
    s2 = svc.create_source(
        source_type="manual",
        title="Doc 2",
        scope="user",
        actor_user_id=user_a,
    )

    # Evidence is mandatory.
    with pytest.raises(ValidationError):
        svc.create_fact(
            subject_entity_id=e1.id,
            relation_id=rel.id,
            object_value="v1",
            object_datatype="string",
            evidence=[],
            scope="user",
            actor_user_id=user_a,
        )

    fact = svc.create_fact(
        subject_entity_id=e1.id,
        relation_id=rel.id,
        object_value="v1",
        object_datatype="string",
        evidence=[EvidenceInput(source_id=s1.id, excerpt="Quote 1", locator="p.1")],
        scope="user",
        actor_user_id=user_a,
    )
    assert fact.version == 1

    # Multiple sources can support the same fact; duplicate locator fails with ConflictError.
    with_second = svc.add_fact_evidence(
        fact.id,
        evidence=EvidenceInput(source_id=s2.id, excerpt="Quote 2", locator="p.2"),
        actor_user_id=user_a,
    )
    assert len(with_second.evidence) == 2

    with pytest.raises(ConflictError):
        svc.add_fact_evidence(
            fact.id,
            evidence=EvidenceInput(source_id=s2.id, excerpt="Dup", locator="p.2"),
            actor_user_id=user_a,
        )

    # Optimistic concurrency on update & delete.
    updated = svc.update_fact(
        fact.id,
        expected_version=1,
        confidence=0.85,
        verification_status="verified",
        actor_user_id=user_a,
    )
    assert updated.version == 2
    assert updated.verification_status == "verified"
    assert updated.verified_by_user_id == user_a

    with pytest.raises(ConflictError):
        svc.update_fact(
            fact.id,
            expected_version=1,
            confidence=0.5,
            actor_user_id=user_a,
        )

    deleted = svc.delete_fact(fact.id, expected_version=2, actor_user_id=user_a)
    assert deleted.status == "deleted"
    assert deleted.deleted_at is not None


def test_acyclic_self_loop_contradictions_and_temporal_queries(
    knowledge_service_and_users: tuple[KnowledgeService, uuid.UUID, uuid.UUID],
) -> None:
    svc, user_a, _ = knowledge_service_and_users

    a = svc.create_entity(
        slug="a", name="A", entity_type="concept", scope="user", actor_user_id=user_a
    )
    b = svc.create_entity(
        slug="b", name="B", entity_type="concept", scope="user", actor_user_id=user_a
    )
    c = svc.create_entity(
        slug="c", name="C", entity_type="concept", scope="user", actor_user_id=user_a
    )

    is_a = svc.create_relation(
        slug="is-a",
        name="Is A",
        allows_cycles=False,
        allows_self_loop=False,
        scope="user",
        actor_user_id=user_a,
    )
    capital_of = svc.create_relation(
        slug="capital-of",
        name="Capital Of",
        is_functional=True,
        allows_cycles=True,
        scope="user",
        actor_user_id=user_a,
    )
    src = svc.create_source(source_type="manual", title="KB", scope="user", actor_user_id=user_a)

    # Self-loop rejected.
    with pytest.raises(ValidationError):
        svc.create_fact(
            subject_entity_id=a.id,
            relation_id=is_a.id,
            object_entity_id=a.id,
            evidence=[EvidenceInput(source_id=src.id)],
            scope="user",
            actor_user_id=user_a,
        )

    # A -> B -> C allowed; C -> A rejected as cycle.
    svc.create_fact(
        subject_entity_id=a.id,
        relation_id=is_a.id,
        object_entity_id=b.id,
        evidence=[EvidenceInput(source_id=src.id, locator="1")],
        scope="user",
        actor_user_id=user_a,
    )
    svc.create_fact(
        subject_entity_id=b.id,
        relation_id=is_a.id,
        object_entity_id=c.id,
        evidence=[EvidenceInput(source_id=src.id, locator="2")],
        scope="user",
        actor_user_id=user_a,
    )
    with pytest.raises(ValidationError, match="cycle"):
        svc.create_fact(
            subject_entity_id=c.id,
            relation_id=is_a.id,
            object_entity_id=a.id,
            evidence=[EvidenceInput(source_id=src.id, locator="3")],
            scope="user",
            actor_user_id=user_a,
        )

    # Functional conflict preserves both facts and marks both disputed.
    f1 = svc.create_fact(
        subject_entity_id=a.id,
        relation_id=capital_of.id,
        object_value="City1",
        object_datatype="string",
        verification_status="verified",
        evidence=[EvidenceInput(source_id=src.id, locator="c1")],
        scope="user",
        actor_user_id=user_a,
    )
    assert f1.verification_status == "verified"

    f2 = svc.create_fact(
        subject_entity_id=a.id,
        relation_id=capital_of.id,
        object_value="City2",
        object_datatype="string",
        verification_status="verified",
        evidence=[EvidenceInput(source_id=src.id, locator="c2")],
        scope="user",
        actor_user_id=user_a,
    )
    assert f2.verification_status == "disputed"

    disputed_page = svc.list_facts(
        actor_user_id=user_a,
        subject_entity_id=a.id,
        relation_id=capital_of.id,
        verification_status="disputed",
    )
    assert disputed_page.total == 2

    # Temporal validity filtering.
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    t1 = t0 + timedelta(days=10)
    svc.create_fact(
        subject_entity_id=c.id,
        relation_id=capital_of.id,
        object_value="Historic",
        object_datatype="string",
        valid_from=t0,
        valid_until=t1,
        evidence=[EvidenceInput(source_id=src.id, locator="hist")],
        scope="user",
        actor_user_id=user_a,
    )
    assert (
        svc.list_facts(
            actor_user_id=user_a,
            subject_entity_id=c.id,
            as_of=t0 + timedelta(days=5),
        ).total
        == 1
    )
    assert (
        svc.list_facts(
            actor_user_id=user_a,
            subject_entity_id=c.id,
            as_of=t1 + timedelta(days=1),
        ).total
        == 0
    )


def test_source_archival_deletion_ownership_and_provenance_preservation(
    knowledge_service_and_users: tuple[KnowledgeService, uuid.UUID, uuid.UUID],
) -> None:
    svc, user_a, user_b = knowledge_service_and_users

    ent = svc.create_entity(
        slug="prov-ent",
        name="Prov Ent",
        entity_type="concept",
        scope="user",
        actor_user_id=user_a,
    )
    rel = svc.create_relation(
        slug="prov-rel",
        name="Prov Rel",
        scope="user",
        actor_user_id=user_a,
    )
    src = svc.create_source(
        source_type="document",
        title="Prov Source",
        scope="user",
        actor_user_id=user_a,
    )
    fact = svc.create_fact(
        subject_entity_id=ent.id,
        relation_id=rel.id,
        object_value="preserved",
        object_datatype="string",
        evidence=[EvidenceInput(source_id=src.id, excerpt="Keep me", locator="p.1")],
        scope="user",
        actor_user_id=user_a,
    )

    # Cross-user cannot archive or delete (anti-enumeration NotFoundError).
    with pytest.raises(NotFoundError):
        svc.archive_source(src.id, actor_user_id=user_b)
    with pytest.raises(NotFoundError):
        svc.delete_source(src.id, actor_user_id=user_b)

    # Archival is idempotent and preserves fact provenance.
    archived_1 = svc.archive_source(src.id, actor_user_id=user_a)
    assert archived_1.status == "archived"
    assert archived_1.deleted_at is None
    archived_2 = svc.archive_source(src.id, actor_user_id=user_a)
    assert archived_2.status == "archived"

    facts_after_archive = svc.list_facts(actor_user_id=user_a, subject_entity_id=ent.id)
    assert facts_after_archive.total == 1
    assert facts_after_archive.items[0].id == fact.id
    assert len(facts_after_archive.items[0].evidence) == 1

    # Soft deletion sets deleted_at, preserves fact evidence, and rejects repeats.
    deleted = svc.delete_source(src.id, actor_user_id=user_a)
    assert deleted.status == "deleted"
    assert deleted.deleted_at is not None

    with pytest.raises(NotFoundError):
        svc.delete_source(src.id, actor_user_id=user_a)
    with pytest.raises(NotFoundError):
        svc.archive_source(src.id, actor_user_id=user_a)

    facts_after_delete = svc.list_facts(actor_user_id=user_a, subject_entity_id=ent.id)
    assert facts_after_delete.total == 1
    assert len(facts_after_delete.items[0].evidence) == 1

    # System source requires admin privileges.
    sys_src = svc.create_source(
        source_type="system_seed",
        title="Sys Source",
        scope="system",
        is_admin=True,
    )
    with pytest.raises(PermissionDeniedError):
        svc.archive_source(sys_src.id, actor_user_id=user_a, is_admin=False)
    with pytest.raises(PermissionDeniedError):
        svc.delete_source(sys_src.id, actor_user_id=user_a, is_admin=False)
    sys_deleted = svc.delete_source(sys_src.id, is_admin=True)
    assert sys_deleted.status == "deleted"


def test_outbox_cleanup_on_source_archival_deletion_and_retry_state(
    knowledge_service_and_users: tuple[KnowledgeService, uuid.UUID, uuid.UUID],
) -> None:
    svc, user_a, _user_b = knowledge_service_and_users

    src = svc.create_source(
        source_type="document",
        title="Multi-Model Source",
        scope="user",
        actor_user_id=user_a,
    )
    seg_id_1 = uuid.uuid4()
    seg_id_2 = uuid.uuid4()
    with svc._uow_factory() as uow:
        uow.session.add_all(
            [
                KnowledgeDocumentSegment(
                    id=seg_id_1,
                    source_id=src.id,
                    scope="user",
                    owner_id=user_a,
                    segment_index=0,
                    locator="line:1-1",
                    heading_path=[],
                    content="First segment.",
                    content_hash="a" * 64,
                ),
                KnowledgeDocumentSegment(
                    id=seg_id_2,
                    source_id=src.id,
                    scope="user",
                    owner_id=user_a,
                    segment_index=1,
                    locator="line:2-2",
                    heading_path=[],
                    content="Second segment.",
                    content_hash="b" * 64,
                ),
            ]
        )
        outbox = KnowledgeSemanticOutboxRepository(uow.session)
        # Historical completed job from old model + pending job from current model.
        old_job, created_old = outbox.enqueue(
            operation="upsert",
            source_id=src.id,
            scope="user",
            owner_id=user_a,
            embedding_model="old-model",
            embedding_dimensions=384,
            collection_name="nexa_segments_old_model_384d",
            point_ids=[seg_id_1, seg_id_2],
        )
        assert created_old is True
        outbox.mark_completed(old_job.id)

        cur_job, created_cur = outbox.enqueue(
            operation="upsert",
            source_id=src.id,
            scope="user",
            owner_id=user_a,
            embedding_model="new-model",
            embedding_dimensions=768,
            collection_name="nexa_segments_new_model_768d",
            point_ids=[seg_id_1, seg_id_2],
            max_attempts=2,
        )
        assert created_cur is True
        # Deduplicates pending upsert for same target.
        dup_job, created_dup = outbox.enqueue(
            operation="upsert",
            source_id=src.id,
            scope="user",
            owner_id=user_a,
            embedding_model="new-model",
            embedding_dimensions=768,
            collection_name="nexa_segments_new_model_768d",
        )
        assert created_dup is False
        assert dup_job.id == cur_job.id
        uow.commit()

    # Archival supersedes pending upsert and enqueues delete jobs for BOTH historical collections.
    svc.archive_source(src.id, actor_user_id=user_a)
    with svc._uow_factory() as uow:
        outbox = KnowledgeSemanticOutboxRepository(uow.session)
        jobs = outbox.list_for_source(src.id)
        superseded = [j for j in jobs if j.id == cur_job.id][0]
        assert superseded.status == "completed"
        assert superseded.last_error_code == "superseded"

        deletes = [j for j in jobs if j.operation == "delete"]
        assert {j.collection_name for j in deletes} == {
            "nexa_segments_old_model_384d",
            "nexa_segments_new_model_768d",
        }
        for d_job in deletes:
            assert d_job.status == "pending"
            assert set(d_job.point_ids_json) == {str(seg_id_1), str(seg_id_2)}

        # Retry -> dead_letter transition and count_by_status.
        d0 = deletes[0]
        r1 = outbox.mark_retry_or_dead_letter(
            d0.id,
            next_attempt_at=utc_now() + timedelta(seconds=10),
            error_code="qdrant_unavailable",
            error_detail="503",
        )
        assert r1 is not None and r1.status == "pending" and r1.attempt_count == 1
        while r1.attempt_count < r1.max_attempts:
            r1 = outbox.mark_retry_or_dead_letter(
                d0.id,
                next_attempt_at=utc_now() + timedelta(seconds=10),
                error_code="qdrant_unavailable",
            )
            assert r1 is not None
        assert r1.status == "dead_letter"
        counts = outbox.count_by_status()
        assert counts["dead_letter"] == 1
        assert counts["completed"] == 2
        assert counts["pending"] == 1
        uow.commit()

    # Hard-deleting the source leaves the outbox delete jobs intact with point_ids.
    with svc._uow_factory() as uow:
        orm_src = uow.session.get(KnowledgeSource, src.id)
        assert orm_src is not None
        uow.session.delete(orm_src)
        uow.commit()

    with svc._uow_factory() as uow:
        outbox = KnowledgeSemanticOutboxRepository(uow.session)
        remaining_deletes = [
            j for j in outbox.list_for_source(src.id) if j.operation == "delete"
        ]
        assert len(remaining_deletes) == 2
        assert all(
            set(j.point_ids_json) == {str(seg_id_1), str(seg_id_2)}
            for j in remaining_deletes
        )


def test_outbox_terminal_state_protection_and_direct_delete_source_cleanup(
    knowledge_service_and_users: tuple[KnowledgeService, uuid.UUID, uuid.UUID],
) -> None:
    svc, user_a, _user_b = knowledge_service_and_users

    # 1. Terminal-state protection on mark_completed & mark_retry_or_dead_letter.
    src_term = svc.create_source(
        source_type="document",
        title="Terminal State Source",
        scope="user",
        actor_user_id=user_a,
    )
    with svc._uow_factory() as uow:
        outbox = KnowledgeSemanticOutboxRepository(uow.session)
        j_comp, _ = outbox.enqueue(
            operation="upsert",
            source_id=src_term.id,
            scope="user",
            owner_id=user_a,
            embedding_model="m1",
            embedding_dimensions=64,
            collection_name="col_1",
        )
        j_dead, _ = outbox.enqueue(
            operation="delete",
            source_id=src_term.id,
            scope="user",
            owner_id=user_a,
            embedding_model="m1",
            embedding_dimensions=64,
            collection_name="col_1",
            max_attempts=1,
        )
        outbox.mark_completed(j_comp.id)
        # Repeated mark_completed is idempotent.
        again_comp = outbox.mark_completed(j_comp.id)
        assert again_comp is not None and again_comp.status == "completed"
        # Cannot retry a completed job.
        with pytest.raises(ConflictError):
            outbox.mark_retry_or_dead_letter(
                j_comp.id,
                next_attempt_at=utc_now(),
                error_code="err",
            )

        outbox.mark_retry_or_dead_letter(
            j_dead.id,
            next_attempt_at=utc_now(),
            error_code="err",
        )
        assert j_dead.status == "dead_letter"
        # Repeated mark_retry_or_dead_letter on dead_letter is idempotent.
        again_dead = outbox.mark_retry_or_dead_letter(
            j_dead.id,
            next_attempt_at=utc_now(),
            error_code="err2",
        )
        assert again_dead is not None and again_dead.status == "dead_letter"
        # Cannot mark a dead-letter job completed.
        with pytest.raises(ConflictError):
            outbox.mark_completed(j_dead.id)
        uow.commit()

    # 2. Direct delete_source supersedes pending upserts and enqueues delete jobs;
    #    repeated archive_source does not duplicate cleanup jobs.
    src_del = svc.create_source(
        source_type="document",
        title="Direct Delete Source",
        scope="user",
        actor_user_id=user_a,
    )
    seg_id = uuid.uuid4()
    with svc._uow_factory() as uow:
        uow.session.add(
            KnowledgeDocumentSegment(
                id=seg_id,
                source_id=src_del.id,
                scope="user",
                owner_id=user_a,
                segment_index=0,
                locator="line:1-1",
                heading_path=[],
                content="Segment for direct delete.",
                content_hash="c" * 64,
            )
        )
        outbox = KnowledgeSemanticOutboxRepository(uow.session)
        up_job, _ = outbox.enqueue(
            operation="upsert",
            source_id=src_del.id,
            scope="user",
            owner_id=user_a,
            embedding_model="m1",
            embedding_dimensions=64,
            collection_name="col_del",
            point_ids=[seg_id],
        )
        uow.commit()

    svc.delete_source(src_del.id, actor_user_id=user_a)
    with svc._uow_factory() as uow:
        outbox = KnowledgeSemanticOutboxRepository(uow.session)
        jobs = outbox.list_for_source(src_del.id)
        sup = [j for j in jobs if j.id == up_job.id][0]
        assert sup.status == "completed"
        assert sup.last_error_code == "superseded"
        dels = [j for j in jobs if j.operation == "delete"]
        assert len(dels) == 1
        assert dels[0].point_ids_json == [str(seg_id)]

    # 3. Repeated archive_source does not duplicate cleanup work.
    src_arch = svc.create_source(
        source_type="document",
        title="Repeated Archive Source",
        scope="user",
        actor_user_id=user_a,
    )
    with svc._uow_factory() as uow:
        outbox = KnowledgeSemanticOutboxRepository(uow.session)
        outbox.enqueue(
            operation="upsert",
            source_id=src_arch.id,
            scope="user",
            owner_id=user_a,
            embedding_model="m1",
            embedding_dimensions=64,
            collection_name="col_arch",
        )
        uow.commit()

    svc.archive_source(src_arch.id, actor_user_id=user_a)
    svc.archive_source(src_arch.id, actor_user_id=user_a)
    with svc._uow_factory() as uow:
        outbox = KnowledgeSemanticOutboxRepository(uow.session)
        dels = [
            j
            for j in outbox.list_for_source(src_arch.id)
            if j.operation == "delete"
        ]
        assert len(dels) == 1


def test_stage1_service_list_relation_crud_source_hash_and_temporal_patch(
    knowledge_service_and_users: tuple[KnowledgeService, uuid.UUID, uuid.UUID],
) -> None:
    svc, user_a, user_b = knowledge_service_and_users

    # 1. list_entities with query, entity_type, scope, and pagination
    e1 = svc.create_entity(
        slug="alpha-rule",
        name="Alpha Rule",
        entity_type="policy",
        scope="user",
        actor_user_id=user_a,
    )
    e2 = svc.create_entity(
        slug="beta-rule",
        name="Beta Rule",
        entity_type="concept",
        scope="user",
        actor_user_id=user_a,
    )
    svc.create_entity(
        slug="system-base",
        name="System Baseline",
        entity_type="policy",
        scope="system",
        is_admin=True,
    )
    page_alpha = svc.list_entities(actor_user_id=user_a, query="alpha", scope="user")
    assert isinstance(page_alpha, KnowledgeEntityListPage)
    assert [item.id for item in page_alpha.items] == [e1.id]
    assert svc.list_entities(actor_user_id=user_b, scope="user").total == 0

    # 2. Relation CRUD: create, list, get, idempotent update, 409 when active fact uses it, delete
    rel = svc.create_relation(
        slug="governs",
        name="Governs",
        description="Initial",
        scope="user",
        actor_user_id=user_a,
    )
    assert svc.get_relation(rel.id, actor_user_id=user_a).slug == "governs"
    with pytest.raises(NotFoundError):
        svc.get_relation(rel.id, actor_user_id=user_b)

    noop_rel = svc.update_relation(
        rel.id,
        expected_version=rel.version,
        name="Governs",
        actor_user_id=user_a,
    )
    assert noop_rel.version == rel.version

    upd_rel = svc.update_relation(
        rel.id,
        expected_version=rel.version,
        name="Strictly Governs",
        description="Updated desc",
        actor_user_id=user_a,
    )
    assert upd_rel.version == 2
    assert upd_rel.name == "Strictly Governs"
    assert svc.list_relations(actor_user_id=user_a, query="strictly").total == 1

    # 3. Duplicate active source content_hash -> ConflictError(knowledge_source_hash_conflict)
    dup_hash = "ab" * 32
    src = svc.create_source(
        source_type="manual",
        title="Rule Source",
        content_hash=dup_hash,
        scope="user",
        actor_user_id=user_a,
    )
    with pytest.raises(ConflictError) as hash_exc:
        svc.create_source(
            source_type="manual",
            title="Duplicate Hash Source",
            content_hash=dup_hash,
            scope="user",
            actor_user_id=user_a,
        )
    assert hash_exc.value.error_code == "knowledge_source_hash_conflict"
    assert svc.list_sources(actor_user_id=user_a, scope="user").total == 1
    assert svc.get_source(src.id, actor_user_id=user_a).id == src.id

    # 4. Relation deletion blocked while active fact exists; allowed after fact deleted
    t1 = datetime(2026, 1, 1, tzinfo=UTC)
    t2 = datetime(2026, 12, 31, tzinfo=UTC)
    fact = svc.create_fact(
        subject_entity_id=e1.id,
        relation_id=rel.id,
        object_entity_id=e2.id,
        valid_from=t1,
        valid_until=t2,
        evidence=[EvidenceInput(source_id=src.id, excerpt="proof", locator="p1")],
        scope="user",
        actor_user_id=user_a,
    )
    assert svc.get_fact(fact.id, actor_user_id=user_a).id == fact.id

    with pytest.raises(ConflictError) as rel_exc:
        svc.delete_relation(
            rel.id,
            expected_version=upd_rel.version,
            actor_user_id=user_a,
        )
    assert rel_exc.value.error_code == "knowledge_relation_in_use"

    # 5. Independent valid_from / valid_until PATCH (clearing valid_until keeps valid_from)
    fact_v2 = svc.update_fact(
        fact.id,
        expected_version=fact.version,
        valid_until=None,
        actor_user_id=user_a,
    )
    assert fact_v2.version == 2
    assert fact_v2.valid_from == t1
    assert fact_v2.valid_until is None

    deleted_fact = svc.delete_fact(
        fact.id,
        expected_version=fact_v2.version,
        actor_user_id=user_a,
    )
    assert deleted_fact.status == "deleted"

    # Now relation can be deleted cleanly.
    deleted_rel = svc.delete_relation(
        rel.id,
        expected_version=upd_rel.version,
        actor_user_id=user_a,
    )
    assert deleted_rel.status == "deleted"

    # 6. Naive as_of reports field="as_of", and add_fact_evidence rejects archived facts.
    with pytest.raises(ValidationError) as as_of_exc:
        svc.list_facts(actor_user_id=user_a, as_of=datetime(2026, 1, 1))
    assert as_of_exc.value.details.get("field") == "as_of"

    arch_fact = svc.create_fact(
        subject_entity_id=e1.id,
        relation_id=svc.create_relation(
            slug="secondary-rel",
            name="Secondary",
            scope="user",
            actor_user_id=user_a,
        ).id,
        object_value="temp",
        object_datatype="string",
        evidence=[EvidenceInput(source_id=src.id, locator="sec-init")],
        scope="user",
        actor_user_id=user_a,
    )
    with svc._uow_factory() as uow:
        row = uow.session.get(KnowledgeFact, arch_fact.id)
        assert row is not None
        row.status = "archived"
        uow.commit()

    with pytest.raises(NotFoundError):
        svc.add_fact_evidence(
            arch_fact.id,
            evidence=EvidenceInput(source_id=src.id, locator="sec-2"),
            actor_user_id=user_a,
        )
