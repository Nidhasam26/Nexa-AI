"""Live PostgreSQL acceptance tests for attendance rule acquisition and deterministic inference.

Covers Cases A–E against real PostgreSQL with deterministic forward chaining,
autonomous conversational rule acquisition, grounding context generation, provenance,
and the full conversation turn pipeline (/api/v1/conversations/{id}/turns):
- Case A: Attendance = 68 (unverified), threshold = 75 -> derived Not Eligible + provenance
- Case B: Attendance = 82, threshold = 75 -> derived Eligible
- Case C: Attendance = 75 (boundary >= 75) -> derived Eligible
- Case D: Missing attendance -> insufficient knowledge, zero derived eligibility conclusions
- Case E: Conflicting attendance records (68 vs 82, keep_both_disputed) -> conflict_detected,
          both disputed, zero arbitrary selection
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from nexa_ai.core.config import Settings
from nexa_ai.core.database import create_database_manager
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.inference.contracts import GenerationConfig
from nexa_ai.intelligence.grounding import KnowledgeGroundingService
from nexa_ai.intelligence.routing import build_unified_assistant_snapshot, classify_turn_intent
from nexa_ai.knowledge.autonomous_service import AutonomousKnowledgeService
from nexa_ai.knowledge.graph import KnowledgeGraphService
from nexa_ai.knowledge.inference_service import KnowledgeInferenceService
from nexa_ai.knowledge.rule_service import KnowledgeRuleService
from nexa_ai.knowledge.services import KnowledgeService
from nexa_ai.main import create_app
from nexa_ai.security.models import User

pytestmark = pytest.mark.integration


def _cleanup_test_user_postgres(engine: Any, user_id: uuid.UUID) -> None:
    """Remove only synthetic test user records created by this test suite."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "DELETE FROM knowledge_fact_evidence "
                "WHERE fact_id IN (SELECT id FROM knowledge_facts WHERE owner_id = :uid) "
                "   OR source_id IN (SELECT id FROM knowledge_sources WHERE owner_id = :uid)"
            ),
            {"uid": user_id},
        )
        for tbl in (
            "knowledge_semantic_outbox",
            "knowledge_document_segments",
            "knowledge_facts",
            "knowledge_rules",
            "knowledge_acquisition_proposals",
            "knowledge_entities",
            "knowledge_relations",
            "knowledge_sources",
            "user_memory_items",
            "conversations",
        ):
            conn.execute(text(f"DELETE FROM {tbl} WHERE owner_id = :uid"), {"uid": user_id})
        conn.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": user_id})


@pytest.mark.asyncio
async def test_live_postgres_attendance_rules_cases_a_through_e(
    live_postgres_settings: Settings,
) -> None:
    db = create_database_manager(live_postgres_settings)
    engine = db.get_engine()
    user_id = uuid.uuid4()
    tag = user_id.hex[:8]

    with create_unit_of_work(db) as uow:
        uow.session.add(
            User(
                id=user_id,
                email=f"live_att_{tag}@example.com",
                display_name=f"Live Attendance Tester {tag}",
                status="active",
                role="user",
            )
        )
        uow.commit()

    def _uow_factory():  # type: ignore[no-untyped-def]
        return create_unit_of_work(db)

    kb_svc = KnowledgeService(_uow_factory)
    rule_svc = KnowledgeRuleService(_uow_factory)
    inf_svc = KnowledgeInferenceService(_uow_factory)
    graph_svc = KnowledgeGraphService(_uow_factory)
    auto_svc = AutonomousKnowledgeService(
        _uow_factory,
        inference_service=inf_svc,
    )
    grounding_svc = KnowledgeGroundingService(
        knowledge_service=kb_svc,
        graph_service=graph_svc,
        inference_service=inf_svc,
    )

    route_q = classify_turn_intent("Is Zorvan eligible for the examination?")
    unified_snapshot = build_unified_assistant_snapshot(
        route_q,
        base_config=GenerationConfig(model="nexa-mock-v1"),
    )

    try:
        # Step 1: Teach both conditional domain rules conversationally
        rule_prompt = (
            "Learn this domain rule:\n\n"
            "If a student's attendance is below 75%, the student is not eligible "
            "for the examination.\n\n"
            "If attendance is 75% or above, the student is eligible for the examination.\n\n"
            "Store this as a structured, executable knowledge rule, not merely "
            "as conversational text."
        )
        rule_prop = await auto_svc.ingest_natural_text_async(
            actor_user_id=user_id,
            content=rule_prompt,
            title="User-Provided Knowledge",
            input_mode="conversational",
            auto_persist=True,
            epistemic_default="user_confirmed",
        )
        assert rule_prop.lifecycle_stage == "persisted"
        assert len(rule_prop.persisted_rule_ids) == 2

        rules_page = rule_svc.list_rules(actor_user_id=user_id, scope="user", limit=20)
        rule_slugs = {r.slug: r for r in rules_page.items}
        assert "attendance-ineligible" in rule_slugs
        assert "attendance-eligible" in rule_slugs
        assert rule_slugs["attendance-ineligible"].is_enabled is True
        assert rule_slugs["attendance-eligible"].is_enabled is True

        # ------------------------------------------------------------------
        # CASE A: Attendance = 68 (unverified), Threshold = 75 -> Not Eligible
        # ------------------------------------------------------------------
        fact_a_prop = await auto_svc.ingest_natural_text_async(
            actor_user_id=user_id,
            content="Remember that Zorvan has 68% attendance.",
            title="User-Provided Knowledge",
            input_mode="conversational",
            auto_persist=True,
            epistemic_default="user_confirmed",
        )
        assert fact_a_prop.lifecycle_stage == "persisted"
        assert len(fact_a_prop.persisted_fact_ids) == 1
        fact_68_id = uuid.UUID(fact_a_prop.persisted_fact_ids[0])

        ground_a = await grounding_svc.ground_turn(
            owner_id=user_id,
            user_message="Is Zorvan eligible for the examination?",
            agent_snapshot=unified_snapshot,
        )
        assert len(ground_a.derived_facts) >= 1
        assert ground_a.derived_facts[0].derived_by_rule_slug == "attendance-ineligible"
        assert "[DERIVED (not verified)" in (ground_a.context_block or "")

        res_a = inf_svc.run_forward(
            actor_user_id=user_id,
            is_admin=False,
            include_system=True,
            persist_derived=True,
            persist_scope="user",
        )
        assert res_a.termination_reason == "fixpoint"
        assert res_a.complete is True
        assert len(res_a.derived_facts) == 1
        derived_a = res_a.derived_facts[0]
        assert derived_a.persisted_fact_id is not None
        assert derived_a.derived_by_rule_slug == "attendance-ineligible"
        assert derived_a.verification_status == "unverified"
        assert fact_68_id in derived_a.premise_fact_ids
        assert any(fl.flag_code == "attendance-below-minimum" for fl in res_a.emitted_flags)

        # Verify persisted derived fact has rule_derived provenance and stays distinguishable
        persisted_derived_a = kb_svc.get_fact(derived_a.persisted_fact_id, actor_user_id=user_id)
        assert persisted_derived_a.verification_status == "unverified"
        derived_source_a = kb_svc.get_source(
            persisted_derived_a.evidence[0].source_id,
            actor_user_id=user_id,
        )
        assert derived_source_a.source_type == "rule_derived"
        print(
            f"[CASE A] fact_68={fact_68_id} -> derived_fact={derived_a.persisted_fact_id} "
            f"rule={derived_a.derived_by_rule_slug}({derived_a.derived_by_rule_id}) "
            f"source_type={derived_source_a.source_type}"
        )

        kb_svc.update_fact(
            derived_a.persisted_fact_id,
            expected_version=1,
            verification_status="deprecated",
            actor_user_id=user_id,
        )

        # ------------------------------------------------------------------
        # CASE B: Attendance = 82, Threshold = 75 -> Eligible
        # ------------------------------------------------------------------
        prop_b = await auto_svc.ingest_natural_text_async(
            actor_user_id=user_id,
            content="Update Zorvan's attendance from 68 to 82.",
            title="Conversational Knowledge Update",
            input_mode="conversational",
            auto_persist=True,
            explicit_update_mode=True,
            epistemic_default="user_confirmed",
        )
        assert prop_b.lifecycle_stage == "persisted"
        fact_82_id = uuid.UUID(prop_b.persisted_fact_ids[0])

        res_b = inf_svc.run_forward(
            actor_user_id=user_id,
            is_admin=False,
            include_system=True,
            persist_derived=True,
            persist_scope="user",
        )
        assert res_b.termination_reason == "fixpoint"
        assert len(res_b.derived_facts) == 1
        derived_b = res_b.derived_facts[0]
        assert derived_b.persisted_fact_id is not None
        assert derived_b.derived_by_rule_slug == "attendance-eligible"
        assert fact_82_id in derived_b.premise_fact_ids
        assert any(fl.flag_code == "examination-eligible" for fl in res_b.emitted_flags)
        print(
            f"[CASE B] fact_82={fact_82_id} -> derived_fact={derived_b.persisted_fact_id} "
            f"rule={derived_b.derived_by_rule_slug}({derived_b.derived_by_rule_id})"
        )
        kb_svc.update_fact(
            derived_b.persisted_fact_id,
            expected_version=1,
            verification_status="deprecated",
            actor_user_id=user_id,
        )

        # ------------------------------------------------------------------
        # CASE C: Attendance = 75 (Boundary >= 75) -> Eligible
        # ------------------------------------------------------------------
        prop_c = await auto_svc.ingest_natural_text_async(
            actor_user_id=user_id,
            content="Update Zorvan's attendance from 82 to 75.",
            title="Conversational Knowledge Update",
            input_mode="conversational",
            auto_persist=True,
            explicit_update_mode=True,
            epistemic_default="user_confirmed",
        )
        assert prop_c.lifecycle_stage == "persisted"
        fact_75_id = uuid.UUID(prop_c.persisted_fact_ids[0])

        res_c = inf_svc.run_forward(
            actor_user_id=user_id,
            is_admin=False,
            include_system=True,
            persist_derived=False,
        )
        assert res_c.termination_reason == "fixpoint"
        assert len(res_c.derived_facts) == 1
        assert res_c.derived_facts[0].derived_by_rule_slug == "attendance-eligible"
        assert fact_75_id in res_c.derived_facts[0].premise_fact_ids
        print(
            f"[CASE C] fact_75={fact_75_id} -> rule={res_c.derived_facts[0].derived_by_rule_slug}"
            f"({res_c.derived_facts[0].derived_by_rule_id})"
        )

        # ------------------------------------------------------------------
        # CASE D: Missing attendance -> Insufficient evidence, 0 derived facts
        # ------------------------------------------------------------------
        kb_svc.update_fact(
            fact_75_id,
            expected_version=1,
            verification_status="deprecated",
            actor_user_id=user_id,
        )
        res_d = inf_svc.run_forward(
            actor_user_id=user_id,
            is_admin=False,
            include_system=True,
            persist_derived=False,
        )
        assert res_d.termination_reason == "fixpoint"
        assert res_d.derived_facts == ()

        ground_d = await grounding_svc.ground_turn(
            owner_id=user_id,
            user_message="Is Zorvan eligible for the examination?",
            agent_snapshot=unified_snapshot,
        )
        assert ground_d.derived_facts == ()
        assert "Rule-Derived Conclusions" not in (ground_d.context_block or "")
        assert ground_d.epistemic_status in {"insufficient_knowledge", "partially_supported"}

        ground_d_unknown = await grounding_svc.ground_turn(
            owner_id=user_id,
            user_message="Is Liora eligible for the examination?",
            agent_snapshot=unified_snapshot,
        )
        assert ground_d_unknown.derived_facts == ()
        assert "Rule-Derived Conclusions" not in (ground_d_unknown.context_block or "")
        assert ground_d_unknown.epistemic_status in {
            "insufficient_knowledge",
            "partially_supported",
        }
        assert "liora" not in (ground_d_unknown.context_block or "").lower()
        print(
            f"[CASE D] derived={len(res_d.derived_facts)} epistemic={ground_d.epistemic_status} "
            f"unknown_entity_epistemic={ground_d_unknown.epistemic_status}"
        )

        # ------------------------------------------------------------------
        # CASE E: Conflicting attendance records (82 vs 68) -> conflict-aware, 0 derived
        # ------------------------------------------------------------------
        await auto_svc.ingest_natural_text_async(
            actor_user_id=user_id,
            content="Remember that Zorvan has 82% attendance.",
            title="User-Provided Knowledge",
            input_mode="conversational",
            auto_persist=True,
            epistemic_default="user_confirmed",
        )
        conflict_prop = await auto_svc.ingest_natural_text_async(
            actor_user_id=user_id,
            content="Remember that Zorvan has 68% attendance.",
            title="User-Provided Knowledge",
            input_mode="conversational",
            auto_persist=True,
            epistemic_default="user_confirmed",
        )
        assert conflict_prop.lifecycle_stage == "conflict_detected"
        resolved_prop = auto_svc.resolve_proposal(
            proposal_id=conflict_prop.id,
            actor_user_id=user_id,
            action="keep_both_disputed",
        )
        assert resolved_prop.lifecycle_stage in {"persisted", "partially_persisted"}

        res_e = inf_svc.run_forward(
            actor_user_id=user_id,
            is_admin=False,
            include_system=True,
            persist_derived=False,
        )
        assert res_e.termination_reason == "fixpoint"
        assert res_e.derived_facts == ()
        assert any(c.conflict_type == "functional_conflict" for c in res_e.conflicts)

        ground_e = await grounding_svc.ground_turn(
            owner_id=user_id,
            user_message="Is Zorvan eligible for the examination?",
            agent_snapshot=unified_snapshot,
        )
        assert ground_e.derived_facts == ()
        assert ground_e.epistemic_status == "conflict_detected"
        assert len(ground_e.conflicts) >= 1
        print(
            f"[CASE E] derived={len(res_e.derived_facts)} epistemic={ground_e.epistemic_status} "
            f"conflicts={len(ground_e.conflicts)} summaries={ground_e.conflict_summaries}"
        )

        # Intra-bundle functional conflict stages conflict_detected instead of silently persisting
        intra_prop = await auto_svc.ingest_natural_text_async(
            actor_user_id=user_id,
            content="Remember that Kael has 65% attendance. Also remember Kael has 85% attendance.",
            title="User-Provided Knowledge",
            input_mode="conversational",
            auto_persist=True,
            epistemic_default="user_confirmed",
        )
        assert intra_prop.lifecycle_stage == "conflict_detected"
        assert len(intra_prop.candidates["conflicts"]) >= 1

        # Rule conflict resolved via keep_both_disputed disables BOTH existing & new rules
        r_conflict_prop = await auto_svc.ingest_natural_text_async(
            actor_user_id=user_id,
            content="If attendance is below 60%, the student is ineligible for the examination.",
            title="User-Provided Knowledge",
            input_mode="conversational",
            auto_persist=True,
            epistemic_default="user_confirmed",
        )
        assert r_conflict_prop.lifecycle_stage == "conflict_detected"
        auto_svc.resolve_proposal(
            proposal_id=r_conflict_prop.id,
            actor_user_id=user_id,
            action="keep_both_disputed",
        )
        all_user_rules = rule_svc.list_rules(actor_user_id=user_id, scope="user", limit=50)
        inelig_rules = [r for r in all_user_rules.items if "ineligible" in r.slug]
        assert len(inelig_rules) >= 2
        assert all(not r.is_enabled for r in inelig_rules)
    finally:
        _cleanup_test_user_postgres(engine, user_id)
        db.dispose()


@pytest.mark.asyncio
async def test_live_postgres_chat_turn_orchestration_derives_attendance_conclusion(
    live_postgres_settings: Settings,
) -> None:
    """Exercise FastAPI chat turn orchestration (/conversations/{id}/turns) on live Postgres."""
    runtime_settings = live_postgres_settings.model_copy(
        update={
            "inference_provider": "mock",
            "qdrant_url": None,
        }
    )
    app = create_app(settings=runtime_settings)
    db = create_database_manager(live_postgres_settings)
    engine = db.get_engine()
    tag = uuid.uuid4().hex[:10]
    email = f"chat_att_{tag}@example.com"
    created_user_id: uuid.UUID | None = None

    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            reg = await client.post(
                "/api/v1/auth/register",
                json={
                    "email": email,
                    "display_name": f"Chat Attendance {tag}",
                    "password": "Live-Postgres-Inference-Pass-2026!",
                },
            )
            assert reg.status_code in {200, 201}, reg.text
            created_user_id = uuid.UUID(reg.json()["user"]["id"])
            headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

            convo = await client.post(
                "/api/v1/conversations",
                json={
                    "title": "Attendance Deterministic Chat",
                    "metadata": {"unified_assistant": True},
                },
                headers=headers,
            )
            assert convo.status_code == 201
            convo_id = convo.json()["id"]

            # 1. Learn rules in chat
            t1 = await client.post(
                f"/api/v1/conversations/{convo_id}/turns",
                json={
                    "content": (
                        "Learn this domain rule:\n\n"
                        "If a student's attendance is below 75%, the student is not eligible "
                        "for the examination.\n\n"
                        "If attendance is 75% or above, the student is eligible "
                        "for the examination."
                    )
                },
                headers=headers,
            )
            assert t1.status_code in {200, 201}, t1.text
            acq1 = t1.json()["assistant_message"]["metadata"]["autonomous_acquisition"]
            assert acq1["counts"]["rules_activated"] == 2

            # 2. Remember unverified 68% attendance in chat
            t2 = await client.post(
                f"/api/v1/conversations/{convo_id}/turns",
                json={"content": "Remember that Zorvan has 68% attendance."},
                headers=headers,
            )
            assert t2.status_code in {200, 201}, t2.text
            acq2 = t2.json()["assistant_message"]["metadata"]["autonomous_acquisition"]
            assert acq2["counts"]["facts_persisted"] == 1

            # 3. Query eligibility in chat -> real inference derives ineligible
            t3 = await client.post(
                f"/api/v1/conversations/{convo_id}/turns",
                json={"content": "Is Zorvan eligible for the examination?"},
                headers=headers,
            )
            assert t3.status_code in {200, 201}, t3.text
            meta3 = t3.json()["assistant_message"]["metadata"]
            kg3 = meta3["knowledge_grounding"]
            assert kg3["counts"]["derived_facts"] >= 1
            assert any("attendance-ineligible" in ref for ref in kg3["rule_refs"])
            assert any("ineligible" in s.lower() for s in kg3["derived_summaries"])
            print("[CHAT PIPELINE] derived_facts:", kg3["derived_summaries"])
            print("[CHAT PIPELINE] rule_refs:", kg3["rule_refs"])
    finally:
        if created_user_id is not None:
            _cleanup_test_user_postgres(engine, created_user_id)
        db.dispose()
