"""Live PostgreSQL integration tests for migrated Phase 2.0a core domain tables."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from nexa_ai.communication.models import Conversation, Message
from nexa_ai.core.config import Settings
from nexa_ai.core.database import create_database_manager
from nexa_ai.security.models import User

pytestmark = pytest.mark.integration


def test_migrated_core_domain_schema_and_constraints_on_live_postgres(
    live_postgres_settings: Settings,
) -> None:
    manager = create_database_manager(live_postgres_settings)
    engine = manager.get_engine()
    tag = uuid.uuid4().hex[:10]
    email = f"p20a-{tag}@example.com"
    created_user_ids: list[uuid.UUID] = []

    try:
        # 1. Verify native PostgreSQL column types and partial unique index on migrated tables.
        with engine.connect() as conn:
            col_types = {
                (r[0], r[1]): r[2]
                for r in conn.execute(
                    text(
                        """
                        SELECT table_name, column_name, data_type
                        FROM information_schema.columns
                        WHERE table_schema = 'public'
                          AND table_name IN ('users', 'conversations', 'messages')
                        """
                    )
                ).all()
            }
            assert col_types[("users", "id")] == "uuid"
            assert col_types[("users", "created_at")] == "timestamp with time zone"
            assert col_types[("users", "deleted_at")] == "timestamp with time zone"
            assert col_types[("conversations", "owner_id")] == "uuid"
            assert col_types[("conversations", "metadata")] == "jsonb"
            assert col_types[("messages", "conversation_id")] == "uuid"
            assert col_types[("messages", "sender_user_id")] == "uuid"
            assert col_types[("messages", "metadata")] == "jsonb"

            index_defs = {
                r[0]: r[1]
                for r in conn.execute(
                    text(
                        """
                        SELECT indexname, indexdef
                        FROM pg_indexes
                        WHERE schemaname = 'public'
                          AND tablename = 'users'
                        """
                    )
                ).all()
            }
            assert "uq_users_active_email" in index_defs
            assert "UNIQUE INDEX" in index_defs["uq_users_active_email"]
            assert "deleted" in index_defs["uq_users_active_email"]

        # 2. Verify partial unique active-email index, FK RESTRICT, FK CASCADE, and CHECK rules.
        with Session(engine) as session:
            u1 = User(email=email, display_name="PG User One")
            session.add(u1)
            session.commit()
            session.refresh(u1)
            created_user_ids.append(u1.id)
            assert u1.created_at.tzinfo is not None

            # Duplicate active email fails on PostgreSQL.
            session.add(User(email=email, display_name="PG User Duplicate"))
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            # Soft-delete u1 -> same email can register again with a new UUID.
            u1.status = "deleted"
            u1.deleted_at = datetime.now(tz=UTC)
            session.commit()

            u2 = User(email=email, display_name="PG User Reborn")
            session.add(u2)
            session.commit()
            session.refresh(u2)
            u2_id = u2.id
            created_user_ids.append(u2_id)
            assert u2_id != u1.id

            convo = Conversation(
                owner_id=u2_id,
                title="PG Core Domain Chat",
                metadata_json={"source": "postgres-it"},
            )
            session.add(convo)
            session.commit()
            session.refresh(convo)
            convo_id = convo.id

            m1 = Message(
                conversation_id=convo_id,
                sender_user_id=u2_id,
                role="user",
                content="User prompt",
                sequence_number=1,
                metadata_json={"tokens": 2},
            )
            m2 = Message(
                conversation_id=convo_id,
                sender_user_id=None,
                role="assistant",
                content="Assistant reply",
                sequence_number=2,
            )
            session.add_all([m1, m2])
            session.commit()

            # Hard-deleting user while conversations exist is blocked by ON DELETE RESTRICT.
            with pytest.raises(IntegrityError):
                session.execute(
                    text("DELETE FROM users WHERE id = :uid"),
                    {"uid": u2_id},
                )
                session.commit()
            session.rollback()

            # Hard-deleting conversation cascades cleanly to messages via ON DELETE CASCADE.
            session.execute(
                text("DELETE FROM conversations WHERE id = :cid"),
                {"cid": convo_id},
            )
            session.commit()

            remaining_msgs = int(
                session.execute(
                    text("SELECT COUNT(*) FROM messages WHERE conversation_id = :cid"),
                    {"cid": convo_id},
                ).scalar_one()
            )
            assert remaining_msgs == 0
    finally:
        with engine.begin() as conn:
            for uid in created_user_ids:
                conn.execute(text("DELETE FROM conversations WHERE owner_id = :uid"), {"uid": uid})
                conn.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": uid})
        manager.dispose()
        assert manager.is_initialized is False
