"""Live PostgreSQL integration tests for Alembic autogenerate, upgrade, and downgrade."""

import shutil
import uuid
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nexa_ai.core.config import Settings
from nexa_ai.core.database import create_database_manager
from nexa_ai.core.migrations import build_alembic_config, get_migration_heads
from nexa_ai.core.orm import (
    NAMING_CONVENTION,
    TYPE_ANNOTATION_MAP,
    SafeReprMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
)

pytestmark = pytest.mark.integration


def _load_live_postgres_settings() -> Settings:
    settings = Settings()
    if not settings.is_database_configured or settings.database_url is None:
        pytest.skip("NEXA_DATABASE_URL is not configured for PostgreSQL migration tests.")
    if not settings.database_url.get_secret_value().startswith("postgresql"):
        pytest.skip("NEXA_DATABASE_URL does not point to a PostgreSQL database.")
    return settings


def test_production_alembic_commands_and_empty_autogenerate_guard(
    tmp_path: Path,
) -> None:
    _load_live_postgres_settings()

    prod_cfg = build_alembic_config()
    assert get_migration_heads(prod_cfg) == ("a40f7a7a76dc",)
    command.heads(prod_cfg)
    command.current(prod_cfg)
    command.history(prod_cfg)
    command.check(prod_cfg)

    # Confirm autogenerate against an up-to-date schema emits zero redundant migration files.
    isolated_versions = tmp_path / "empty_versions"
    isolated_versions.mkdir()
    script_location = Path(prod_cfg.get_main_option("script_location") or "")
    for migration_file in (script_location / "versions").glob("*.py"):
        shutil.copy2(migration_file, isolated_versions / migration_file.name)
    initial_count = len(list(isolated_versions.glob("*.py")))
    assert initial_count == 1

    empty_check_cfg = build_alembic_config(version_locations=str(isolated_versions))
    command.revision(empty_check_cfg, message="should be skipped", autogenerate=True)
    assert len(list(isolated_versions.glob("*.py"))) == initial_count


def test_alembic_autogenerate_upgrade_and_downgrade_on_live_postgres(
    tmp_path: Path,
) -> None:
    settings = _load_live_postgres_settings()
    assert settings.database_url is not None
    raw_url = settings.database_url.get_secret_value()

    manager = create_database_manager(settings)
    engine = manager.get_engine()

    test_schema = "nexa_p13_mig_test"
    versions_dir = tmp_path / "pg_versions"
    versions_dir.mkdir()

    class PgMigBase(SafeReprMixin, DeclarativeBase):
        metadata = MetaData(naming_convention=NAMING_CONVENTION, schema=test_schema)
        type_annotation_map = TYPE_ANNOTATION_MAP

    class PgMigEntity(UUIDPrimaryKeyMixin, TimestampMixin, PgMigBase):
        __abstract__ = True

    class MigParent(PgMigEntity):
        __tablename__ = "mig_parents"
        __table_args__ = (
            UniqueConstraint("scope", "slug"),
            Index(None, "scope", "slug"),
            CheckConstraint("weight >= 0", name="weight_non_negative"),
            {"schema": test_schema},
        )

        scope: Mapped[str] = mapped_column(String(32), nullable=False)
        slug: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
        weight: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    class MigChild(PgMigEntity):
        __tablename__ = "mig_children"
        __table_args__ = ({"schema": test_schema},)

        parent_id: Mapped[uuid.UUID] = mapped_column(
            ForeignKey(f"{test_schema}.mig_parents.id", ondelete="CASCADE"),
            nullable=False,
        )
        label: Mapped[str] = mapped_column(String(80), nullable=False)

    assert MigParent.__tablename__ == "mig_parents"
    assert MigChild.__tablename__ == "mig_children"

    def include_only_test_schema(
        name: str | None,
        type_: str,
        parent_names: dict[str, Any],
    ) -> bool:
        if type_ == "schema":
            return name == test_schema
        return parent_names.get("schema_name") == test_schema

    with engine.begin() as conn:
        conn.execute(text(f"DROP SCHEMA IF EXISTS {test_schema} CASCADE"))
        conn.execute(text(f"CREATE SCHEMA {test_schema}"))

    try:
        cfg = build_alembic_config(
            version_locations=str(versions_dir),
            target_metadata=PgMigBase.metadata,
            database_url=raw_url,
            version_table_schema=test_schema,
            include_schemas=True,
            include_name=include_only_test_schema,
        )

        # 1. Autogenerate migration against live PostgreSQL isolated schema.
        command.revision(cfg, message="create isolated mig tables", autogenerate=True)
        generated_files = list(versions_dir.glob("*.py"))
        assert len(generated_files) == 1
        migration_content = generated_files[0].read_text(encoding="utf-8")
        assert "op.create_table(" in migration_content
        assert "op.drop_table(" in migration_content
        assert raw_url not in migration_content

        # 2. Apply upgrade head and verify tables, types, constraints, and version table.
        command.upgrade(cfg, "head")
        heads = get_migration_heads(cfg)
        assert len(heads) == 1

        with engine.connect() as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    text(
                        """
                        SELECT table_name
                        FROM information_schema.tables
                        WHERE table_schema = :schema
                        """
                    ),
                    {"schema": test_schema},
                ).all()
            }
            assert {"mig_parents", "mig_children", "alembic_version"} <= tables

            applied_rev = conn.execute(
                text(f"SELECT version_num FROM {test_schema}.alembic_version")
            ).scalar_one()
            assert applied_rev == heads[0]

            col_types = {
                row[0]: row[1]
                for row in conn.execute(
                    text(
                        """
                        SELECT column_name, data_type
                        FROM information_schema.columns
                        WHERE table_schema = :schema
                          AND table_name = 'mig_parents'
                        """
                    ),
                    {"schema": test_schema},
                ).all()
            }
            assert col_types["id"] == "uuid"
            assert col_types["created_at"] == "timestamp with time zone"
            assert col_types["updated_at"] == "timestamp with time zone"

            constraints = {
                row[0]
                for row in conn.execute(
                    text(
                        """
                        SELECT conname
                        FROM pg_constraint
                        WHERE conrelid IN (
                            'nexa_p13_mig_test.mig_parents'::regclass,
                            'nexa_p13_mig_test.mig_children'::regclass
                        )
                        """
                    )
                ).all()
            }
            assert "pk_mig_parents" in constraints
            assert "pk_mig_children" in constraints
            assert "uq_mig_parents_scope_slug" in constraints
            assert "ck_mig_parents_weight_non_negative" in constraints
            assert "fk_mig_children_parent_id_mig_parents" in constraints

        # 3. Verify zero drift and empty-revision skip after upgrade.
        command.check(cfg)
        command.revision(cfg, message="should skip duplicate", autogenerate=True)
        assert len(list(versions_dir.glob("*.py"))) == 1

        # 4. Downgrade to base and verify tables are cleanly removed.
        command.downgrade(cfg, "base")
        with engine.connect() as conn:
            remaining_tables = {
                row[0]
                for row in conn.execute(
                    text(
                        """
                        SELECT table_name
                        FROM information_schema.tables
                        WHERE table_schema = :schema
                        """
                    ),
                    {"schema": test_schema},
                ).all()
            }
            assert "mig_parents" not in remaining_tables
            assert "mig_children" not in remaining_tables
            applied_after = conn.execute(
                text(f"SELECT version_num FROM {test_schema}.alembic_version")
            ).all()
            assert applied_after == []
    finally:
        with engine.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {test_schema} CASCADE"))
        with engine.connect() as conn:
            schema_exists = conn.execute(
                text(
                    """
                    SELECT COUNT(*)
                    FROM information_schema.schemata
                    WHERE schema_name = :schema
                    """
                ),
                {"schema": test_schema},
            ).scalar_one()
        manager.dispose()
        assert schema_exists == 0
