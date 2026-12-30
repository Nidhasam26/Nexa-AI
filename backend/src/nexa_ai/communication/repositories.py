"""SQLAlchemy 2.0 repositories for ``Conversation`` and ``Message`` entities.

Repositories never commit transactions; transaction ownership belongs strictly
to ``ConversationService`` / ``UnitOfWork``.
"""

import uuid

from sqlalchemy import delete, func, select

from nexa_ai.communication.models import Conversation, ConversationStatus, Message
from nexa_ai.core.exceptions import ValidationError
from nexa_ai.core.repository import BaseRepository, Page, PageRequest


class ConversationRepository(BaseRepository[Conversation, uuid.UUID]):
    """Owner-scoped persistence queries for ``Conversation`` aggregates."""

    model = Conversation
    filterable_fields = frozenset({"owner_id", "status"})

    def get_for_owner(
        self,
        conversation_id: uuid.UUID,
        owner_id: uuid.UUID,
        *,
        include_deleted: bool = False,
        for_update: bool = False,
    ) -> Conversation | None:
        """Fetch a conversation strictly scoped to ``owner_id``.

        When ``for_update=True``, applies ``SELECT ... FOR UPDATE`` so PostgreSQL
        acquires a row-level lock on this parent conversation row during message
        sequencing. SQLite ignores ``FOR UPDATE``; PostgreSQL is authoritative
        for concurrent row locking.
        """
        stmt = self._base_select().where(
            Conversation.id == conversation_id,
            Conversation.owner_id == owner_id,
        )
        if not include_deleted:
            stmt = stmt.where(Conversation.status != "deleted")
        if for_update:
            stmt = stmt.with_for_update()
        return self._execute_scalar_one_or_none(stmt)

    def list_for_owner(
        self,
        owner_id: uuid.UUID,
        *,
        status: ConversationStatus | None = None,
        include_deleted: bool = False,
        page: PageRequest | None = None,
    ) -> Page[Conversation]:
        """List bounded pages of conversations belonging strictly to ``owner_id``."""
        if status == "deleted" and not include_deleted:
            raise ValidationError(
                "Filtering by deleted conversation status is not permitted.",
                details={"field": "status"},
            )

        stmt = self._base_select().where(Conversation.owner_id == owner_id)
        if status is not None:
            stmt = stmt.where(Conversation.status == status)
        elif not include_deleted:
            stmt = stmt.where(Conversation.status != "deleted")

        activity_ts = func.coalesce(Conversation.last_message_at, Conversation.created_at)
        stmt = stmt.order_by(
            activity_ts.desc(),
            Conversation.created_at.desc(),
            Conversation.id.asc(),
        )
        return self._execute_page(stmt, page=page, apply_default_ordering=False)


class MessageRepository(BaseRepository[Message, uuid.UUID]):
    """Persistence queries for deterministically ordered ``Message`` records."""

    model = Message
    filterable_fields = frozenset({"conversation_id", "role"})

    def get_next_sequence_number(self, conversation_id: uuid.UUID) -> int:
        """Compute the next 1-based monotonic sequence number for ``conversation_id``."""
        stmt = select(func.coalesce(func.max(Message.sequence_number), 0) + 1).where(
            Message.conversation_id == conversation_id
        )
        return int(self._session.execute(stmt).scalar_one())

    def list_for_conversation(
        self,
        conversation_id: uuid.UUID,
        *,
        page: PageRequest | None = None,
    ) -> Page[Message]:
        """Return bounded pages of messages ordered strictly by ``sequence_number ASC``."""
        stmt = (
            self._base_select()
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.sequence_number.asc(), Message.id.asc())
        )
        return self._execute_page(stmt, page=page, apply_default_ordering=False)

    def list_recent_for_conversation(
        self,
        conversation_id: uuid.UUID,
        *,
        limit: int,
        up_to_sequence: int | None = None,
    ) -> tuple[Message, ...]:
        """Return up to ``limit`` most recent messages in strict chronological order."""
        if limit < 1:
            raise ValidationError(
                "History limit must be at least 1.",
                details={"field": "limit"},
            )
        stmt = self._base_select().where(Message.conversation_id == conversation_id)
        if up_to_sequence is not None:
            stmt = stmt.where(Message.sequence_number <= up_to_sequence)
        stmt = stmt.order_by(
            Message.sequence_number.desc(),
            Message.id.desc(),
        ).limit(limit)
        newest_first = list(self._session.scalars(stmt).all())
        newest_first.reverse()
        return tuple(newest_first)

    def get_for_conversation(
        self,
        message_id: uuid.UUID,
        conversation_id: uuid.UUID,
    ) -> Message | None:
        """Fetch a single message strictly scoped to ``conversation_id``."""
        stmt = self._base_select().where(
            Message.id == message_id,
            Message.conversation_id == conversation_id,
        )
        return self._execute_scalar_one_or_none(stmt)

    def get_latest_for_conversation(
        self,
        conversation_id: uuid.UUID,
    ) -> Message | None:
        """Return the highest-sequence remaining message for ``conversation_id``."""
        stmt = (
            self._base_select()
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.sequence_number.desc(), Message.id.desc())
            .limit(1)
        )
        return self._execute_scalar_one_or_none(stmt)

    def delete_from_sequence(
        self,
        conversation_id: uuid.UUID,
        min_sequence: int,
    ) -> int:
        """Delete messages in ``conversation_id`` with ``sequence_number >= min_sequence``."""
        stmt = delete(Message).where(
            Message.conversation_id == conversation_id,
            Message.sequence_number >= min_sequence,
        )
        result = self._session.execute(stmt)
        return int(getattr(result, "rowcount", 0) or 0)

    def delete_message_instance(self, message: Message) -> None:
        """Delete a single persisted ``Message`` within the active unit of work."""
        self._session.delete(message)


__all__ = ["ConversationRepository", "MessageRepository"]
