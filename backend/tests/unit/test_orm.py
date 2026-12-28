"""Unit tests for SQLAlchemy 2.0 ORM architecture, mixins, naming conventions, and discovery."""

import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    UniqueConstraint,
    create_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from nexa_ai.core.database import NAMING_CONVENTION as DATABASE_NAMING_CONVENTION
from nexa_ai.core.database import Base as DatabaseBase
from nexa_ai.core.models import discover_models, iter_candidate_model_modules
from nexa_ai.core.orm import (
    NAMING_CONVENTION,
    TYPE_ANNOTATION_MAP,
    Base,
    EntityBase,
    SafeReprMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
)

pytestmark = pytest.mark.unit


def _make_isolated_base() -> tuple[type[DeclarativeBase], type[DeclarativeBase]]:
    """Build an isolated Base + EntityBase mirroring core.orm without mutating Base.metadata."""

    class IsolatedBase(SafeReprMixin, DeclarativeBase):
        metadata = MetaData(naming_convention=NAMING_CONVENTION)
        type_annotation_map = TYPE_ANNOTATION_MAP

    class IsolatedEntityBase(UUIDPrimaryKeyMixin, TimestampMixin, IsolatedBase):
        __abstract__ = True

    return IsolatedBase, IsolatedEntityBase


def test_production_base_reexports_and_registers_phase2_core_tables() -> None:
    assert DatabaseBase is Base
    assert DATABASE_NAMING_CONVENTION == NAMING_CONVENTION
    assert issubclass(EntityBase, Base)
    assert EntityBase.__abstract__ is True
    assert uuid.UUID in Base.type_annotation_map
    assert datetime in Base.type_annotation_map
    discovered = discover_models()
    assert discovered == (
        "nexa_ai.agents.models",
        "nexa_ai.communication.models",
        "nexa_ai.knowledge.models",
        "nexa_ai.memory.models",
        "nexa_ai.security.models",
    )
    assert set(Base.metadata.tables.keys()) == {
        "agents",
        "users",
        "auth_credentials",
        "auth_sessions",
        "conversations",
        "messages",
        "knowledge_acquisition_proposals",
        "knowledge_document_segments",
        "knowledge_entities",
        "knowledge_fact_evidence",
        "knowledge_facts",
        "knowledge_relations",
        "knowledge_rules",
        "knowledge_semantic_outbox",
        "knowledge_sources",
        "user_memory_items",
    }


def test_metadata_naming_conventions_for_single_and_composite_constraints() -> None:
    isolated_base, isolated_entity_base = _make_isolated_base()

    class ParentSample(isolated_entity_base):  # type: ignore[valid-type, misc]
        __tablename__ = "sample_parents"
        __table_args__ = (
            UniqueConstraint("tenant_key", "slug"),
            Index(None, "tenant_key", "slug"),
            CheckConstraint("rank >= 0", name="rank_non_negative"),
        )

        tenant_key: Mapped[str] = mapped_column(String(32), nullable=False)
        slug: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
        rank: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    class ChildSample(isolated_entity_base):  # type: ignore[valid-type, misc]
        __tablename__ = "sample_children"

        parent_id: Mapped[uuid.UUID] = mapped_column(
            ForeignKey("sample_parents.id", ondelete="CASCADE"),
            nullable=False,
        )

    parent_table = isolated_base.metadata.tables["sample_parents"]
    child_table = isolated_base.metadata.tables["sample_children"]

    assert parent_table.primary_key.name == "pk_sample_parents"
    assert child_table.primary_key.name == "pk_sample_children"

    uq_names = {
        c.name for c in parent_table.constraints if isinstance(c, UniqueConstraint)
    }
    assert "uq_sample_parents_tenant_key_slug" in uq_names

    ck_names = {
        c.name for c in parent_table.constraints if isinstance(c, CheckConstraint)
    }
    assert "ck_sample_parents_rank_non_negative" in ck_names

    ix_names = {ix.name for ix in parent_table.indexes}
    assert "ix_sample_parents_slug" in ix_names
    assert "ix_sample_parents_tenant_key_slug" in ix_names

    fk_names = {fk.constraint.name for fk in child_table.foreign_keys if fk.constraint}
    assert "fk_sample_children_parent_id_sample_parents" in fk_names

    # Verify column ordering places UUID PK first and timestamps last.
    column_names = list(parent_table.columns.keys())
    assert column_names[0] == "id"
    assert column_names[-2:] == ["created_at", "updated_at"]


def test_uuid_generation_timestamps_and_safe_repr_on_sqlite() -> None:
    isolated_base, isolated_entity_base = _make_isolated_base()

    class SecretBearingRecord(isolated_entity_base):  # type: ignore[valid-type, misc]
        __tablename__ = "secret_bearing_records"

        label: Mapped[str] = mapped_column(String(64), nullable=False)
        secret_token: Mapped[str] = mapped_column(String(128), nullable=False)

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    isolated_base.metadata.create_all(engine)

    try:
        with Session(engine) as session:
            first = SecretBearingRecord(label="alpha", secret_token="TOP_SECRET_DO_NOT_LEAK")
            second = SecretBearingRecord(label="beta", secret_token="SECOND_SECRET")
            explicit_id = uuid.uuid4()
            third = SecretBearingRecord(
                id=explicit_id,
                label="gamma",
                secret_token="THIRD_SECRET",
            )
            session.add_all([first, second, third])
            session.commit()

            assert isinstance(first.id, uuid.UUID)
            assert first.id.version == 4
            assert first.id != second.id
            assert third.id == explicit_id

            # Safe __repr__ must expose only primary keys, never sensitive attributes.
            rendered = repr(first)
            assert "SecretBearingRecord" in rendered
            assert str(first.id) in rendered
            assert "TOP_SECRET_DO_NOT_LEAK" not in rendered
            assert "alpha" not in rendered

            created_initial = first.created_at
            updated_initial = first.updated_at
            assert isinstance(created_initial, datetime)
            assert isinstance(updated_initial, datetime)
            assert created_initial <= updated_initial

            time.sleep(0.02)
            first.label = "alpha-updated"
            session.commit()
            session.refresh(first)

            # SQLite drops tzinfo on round-trip; compare normalized UTC values.
            created_after = (
                first.created_at.replace(tzinfo=UTC)
                if first.created_at.tzinfo is None
                else first.created_at
            )
            updated_after = (
                first.updated_at.replace(tzinfo=UTC)
                if first.updated_at.tzinfo is None
                else first.updated_at
            )
            created_before = (
                created_initial.replace(tzinfo=UTC)
                if created_initial.tzinfo is None
                else created_initial
            )
            updated_before = (
                updated_initial.replace(tzinfo=UTC)
                if updated_initial.tzinfo is None
                else updated_initial
            )
            assert created_after == created_before
            assert updated_after > updated_before
    finally:
        engine.dispose()


def test_discover_models_skips_missing_and_imports_present_modules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Phase 3.0a registers ORM models in agents, communication, and security.
    candidates = iter_candidate_model_modules()
    assert len(candidates) == 14
    discovered_default = discover_models()
    assert discovered_default == (
        "nexa_ai.agents.models",
        "nexa_ai.communication.models",
        "nexa_ai.knowledge.models",
        "nexa_ai.memory.models",
        "nexa_ai.security.models",
    )

    # Create a temporary synthetic module to prove dynamic discovery imports it cleanly
    # and repeated discovery is idempotent without duplicate registrations.
    pkg_dir = tmp_path / "synthetic_domain_pkg"
    pkg_dir.mkdir()
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "models.py").write_text(
        "IMPORT_COUNT = 1\n",
        encoding="utf-8",
    )

    # Create a broken models.py to prove genuine import errors are never swallowed.
    broken_dir = tmp_path / "broken_domain_pkg"
    broken_dir.mkdir()
    (broken_dir / "__init__.py").write_text("", encoding="utf-8")
    (broken_dir / "models.py").write_text(
        "import definitely_nonexistent_dependency_xyz\n",
        encoding="utf-8",
    )

    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        first_found = discover_models(
            package_names=(),
            extra_modules=(
                "synthetic_domain_pkg.models",
                "synthetic_domain_pkg.models",  # duplicate should be deduplicated
                "synthetic_domain_pkg.nonexistent_models",
            ),
        )
        assert first_found == ("synthetic_domain_pkg.models",)
        assert "synthetic_domain_pkg.models" in sys.modules
        first_module_obj = sys.modules["synthetic_domain_pkg.models"]

        # Repeated discovery must return the same module object with zero side effects.
        second_found = discover_models(
            package_names=(),
            extra_modules=("synthetic_domain_pkg.models",),
        )
        assert second_found == ("synthetic_domain_pkg.models",)
        assert sys.modules["synthetic_domain_pkg.models"] is first_module_obj
        assert set(Base.metadata.tables.keys()) == {
            "agents",
            "users",
            "auth_credentials",
            "auth_sessions",
            "conversations",
            "messages",
            "knowledge_acquisition_proposals",
        "knowledge_document_segments",
            "knowledge_entities",
            "knowledge_fact_evidence",
            "knowledge_facts",
            "knowledge_relations",
            "knowledge_rules",
            "knowledge_semantic_outbox",
            "knowledge_sources",
            "user_memory_items",
        }

        # Genuine import errors inside an existing models.py must propagate.
        with pytest.raises(ModuleNotFoundError, match="definitely_nonexistent_dependency_xyz"):
            discover_models(
                package_names=(),
                extra_modules=("broken_domain_pkg.models",),
            )
    finally:
        sys.modules.pop("synthetic_domain_pkg.models", None)
        sys.modules.pop("synthetic_domain_pkg", None)
        sys.modules.pop("broken_domain_pkg.models", None)
        sys.modules.pop("broken_domain_pkg", None)
