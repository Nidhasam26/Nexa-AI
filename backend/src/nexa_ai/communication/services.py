"""Domain service for Nexa-AI conversations and deterministically ordered messages."""

import asyncio
import json
import logging
import uuid
from collections.abc import Callable, Mapping
from typing import Any, Literal, cast

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from nexa_ai.communication.domain_events import (
    ConversationArchivedEvent,
    ConversationCreatedEvent,
    ConversationDeletedEvent,
    ConversationUnarchivedEvent,
    MessageCreatedEvent,
)
from nexa_ai.communication.models import Conversation, ConversationStatus, Message, MessageRole
from nexa_ai.communication.repositories import ConversationRepository, MessageRepository
from nexa_ai.core.database import DatabaseManager
from nexa_ai.core.events import BaseEvent, EventPublisher
from nexa_ai.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from nexa_ai.core.orm import utc_now
from nexa_ai.core.repository import Page, PageRequest
from nexa_ai.core.unit_of_work import create_unit_of_work
from nexa_ai.security.repositories import UserRepository

logger = logging.getLogger("nexa_ai.communication.services")

InternalMessageRole = Literal["assistant", "system", "tool"]
_INTERNAL_MESSAGE_ROLES: frozenset[str] = frozenset({"assistant", "system", "tool"})

DEFAULT_CONVERSATION_TITLE = "New conversation"
MAX_CONVERSATION_TITLE_LENGTH = 200
MAX_MESSAGE_CONTENT_LENGTH = 32_768
MAX_METADATA_BYTES = 16_384
MAX_METADATA_DEPTH = 4
MAX_METADATA_KEYS = 140


def normalize_conversation_title(raw_title: str) -> str:
    """Validate and trim a conversation title."""
    normalized = raw_title.strip()
    if not normalized or len(normalized) > MAX_CONVERSATION_TITLE_LENGTH:
        raise ValidationError(
            f"Conversation title must be between 1 and {MAX_CONVERSATION_TITLE_LENGTH} characters.",
            details={"field": "title"},
        )
    return normalized


def validate_message_content(raw_content: str) -> str:
    """Ensure message content is non-empty and within bounded length."""
    if not raw_content or not raw_content.strip():
        raise ValidationError(
            "Message content cannot be empty.",
            details={"field": "content"},
        )
    if len(raw_content) > MAX_MESSAGE_CONTENT_LENGTH:
        raise ValidationError(
            f"Message content exceeds maximum length of {MAX_MESSAGE_CONTENT_LENGTH} characters.",
            details={"field": "content", "max_length": MAX_MESSAGE_CONTENT_LENGTH},
        )
    return raw_content


def _check_metadata_depth_and_keys(value: Any, *, depth: int, counter: list[int]) -> None:
    if depth > MAX_METADATA_DEPTH:
        raise ValidationError(
            f"Metadata nesting exceeds maximum depth of {MAX_METADATA_DEPTH}.",
            details={"field": "metadata"},
        )
    if isinstance(value, Mapping):
        counter[0] += len(value)
        if counter[0] > MAX_METADATA_KEYS:
            raise ValidationError(
                f"Metadata exceeds maximum key count of {MAX_METADATA_KEYS}.",
                details={"field": "metadata"},
            )
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValidationError(
                    "Metadata keys must be strings.",
                    details={"field": "metadata"},
                )
            _check_metadata_depth_and_keys(item, depth=depth + 1, counter=counter)
    elif isinstance(value, list):
        for item in value:
            _check_metadata_depth_and_keys(item, depth=depth + 1, counter=counter)


def validate_metadata(metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    """Validate and copy a bounded JSON-serializable metadata dictionary."""
    if metadata is None:
        return {}
    if not isinstance(metadata, Mapping):
        raise ValidationError("Metadata must be a JSON object.", details={"field": "metadata"})

    _check_metadata_depth_and_keys(metadata, depth=1, counter=[0])
    try:
        serialized = json.dumps(metadata, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValidationError(
            "Metadata must contain only JSON-serializable values.",
            details={"field": "metadata"},
        ) from exc

    if len(serialized.encode("utf-8")) > MAX_METADATA_BYTES:
        raise ValidationError(
            f"Metadata exceeds maximum serialized size of {MAX_METADATA_BYTES} bytes.",
            details={"field": "metadata", "max_bytes": MAX_METADATA_BYTES},
        )

    parsed: dict[str, Any] = json.loads(serialized)
    return parsed


class ConversationService:
    """Owns conversation/message business rules, ownership checks, UoW, and post-commit events."""

    def __init__(
        self,
        *,
        db_manager: DatabaseManager,
        event_publisher: EventPublisher | None = None,
    ) -> None:
        self._db_manager = db_manager
        self._event_publisher = event_publisher

    @property
    def db_manager(self) -> DatabaseManager:
        """Return the ``DatabaseManager`` backing this service's unit-of-work boundaries."""
        return self._db_manager

    @staticmethod
    def _require_active_owner(session: Session, owner_id: uuid.UUID) -> None:
        """Ensure ``owner_id`` references an existing active user account."""
        if not UserRepository(session).is_active_user(owner_id):
            raise PermissionDeniedError("An active user account is required for this operation.")

    async def _publish_after_commit(self, event: BaseEvent) -> None:
        """Best-effort post-commit event publication that never undoes a committed write."""
        if self._event_publisher is None:
            return
        try:
            result = await self._event_publisher.publish(event, fail_fast=False)
            if result.has_failures:
                logger.warning(
                    "Conversation domain event handlers reported failures after commit",
                    extra={
                        "event_type": event.name,
                        "event_id": str(event.event_id),
                        "failure_count": len(result.failures),
                    },
                )
        except Exception:
            logger.exception(
                "Conversation domain event publication failed after commit",
                extra={"event_type": event.name, "event_id": str(event.event_id)},
            )

    async def create_conversation(
        self,
        *,
        owner_id: uuid.UUID,
        title: str = DEFAULT_CONVERSATION_TITLE,
        metadata: Mapping[str, Any] | None = None,
        agent_id: uuid.UUID | None = None,
        agent_validator: Callable[[Session, uuid.UUID, uuid.UUID], None] | None = None,
    ) -> Conversation:
        """Create a new active conversation owned by an active user.

        When ``agent_id`` is provided, ``agent_validator(session, agent_id, owner_id)``
        runs inside the same transaction so the communication module remains decoupled
        from domain-specific agent persistence.
        """
        normalized_title = normalize_conversation_title(title)
        validated_metadata = validate_metadata(metadata)

        def _create_tx() -> Conversation:
            try:
                with create_unit_of_work(self._db_manager) as uow:
                    self._require_active_owner(uow.session, owner_id)
                    if agent_id is not None and agent_validator is not None:
                        agent_validator(uow.session, agent_id, owner_id)
                    repo = ConversationRepository(uow.session)
                    created = repo.add(
                        Conversation(
                            owner_id=owner_id,
                            agent_id=agent_id,
                            title=normalized_title,
                            status="active",
                            metadata_json=validated_metadata,
                        ),
                        flush=True,
                    )
                    uow.commit()
                    return created
            except IntegrityError as exc:
                raise ConflictError(
                    "Conversation could not be created due to a state conflict."
                ) from exc

        conversation = await asyncio.to_thread(_create_tx)

        await self._publish_after_commit(
            ConversationCreatedEvent(
                conversation_id=conversation.id,
                owner_id=owner_id,
                source="communication",
            )
        )
        return conversation

    def get_conversation(
        self,
        *,
        conversation_id: uuid.UUID,
        owner_id: uuid.UUID,
    ) -> Conversation:
        """Retrieve a non-deleted conversation strictly owned by ``owner_id``."""
        with create_unit_of_work(self._db_manager) as uow:
            self._require_active_owner(uow.session, owner_id)
            conversation = ConversationRepository(uow.session).get_for_owner(
                conversation_id,
                owner_id,
            )
            if conversation is None:
                raise NotFoundError(
                    "Conversation was not found.",
                    details={"entity": "Conversation"},
                )
            uow.session.expunge(conversation)
            return conversation

    def list_conversations(
        self,
        *,
        owner_id: uuid.UUID,
        status: ConversationStatus | None = None,
        page: PageRequest | None = None,
    ) -> Page[Conversation]:
        """List paginated non-deleted conversations owned by ``owner_id``."""
        with create_unit_of_work(self._db_manager) as uow:
            self._require_active_owner(uow.session, owner_id)
            result = ConversationRepository(uow.session).list_for_owner(
                owner_id,
                status=status,
                page=page,
            )
            for item in result.items:
                uow.session.expunge(item)
            return result

    async def update_conversation_title(
        self,
        *,
        conversation_id: uuid.UUID,
        owner_id: uuid.UUID,
        title: str,
    ) -> Conversation:
        """Update the title of an owned non-deleted conversation."""
        normalized_title = normalize_conversation_title(title)

        def _update_tx() -> Conversation:
            with create_unit_of_work(self._db_manager) as uow:
                self._require_active_owner(uow.session, owner_id)
                conversation = ConversationRepository(uow.session).get_for_owner(
                    conversation_id,
                    owner_id,
                )
                if conversation is None:
                    raise NotFoundError(
                        "Conversation was not found.",
                        details={"entity": "Conversation"},
                    )
                conversation.title = normalized_title
                uow.flush()
                uow.commit()
                return conversation

        return await asyncio.to_thread(_update_tx)

    async def update_conversation_agent(
        self,
        *,
        conversation_id: uuid.UUID,
        owner_id: uuid.UUID,
        agent_id: uuid.UUID | None,
        agent_validator: Callable[[Session, uuid.UUID, uuid.UUID], None] | None = None,
        pre_commit_guard: Callable[[], None] | None = None,
    ) -> Conversation:
        """Atomically bind or unbind ``agent_id`` on an owned active conversation."""

        def _update_agent_tx() -> Conversation:
            try:
                with create_unit_of_work(self._db_manager) as uow:
                    self._require_active_owner(uow.session, owner_id)
                    conversation = ConversationRepository(uow.session).get_for_owner(
                        conversation_id,
                        owner_id,
                        for_update=True,
                    )
                    if conversation is None:
                        raise NotFoundError(
                            "Conversation was not found.",
                            details={"entity": "Conversation"},
                        )
                    if conversation.status != "active":
                        raise ConflictError(
                            "Agent binding can only be changed on active conversations."
                        )
                    if agent_id is not None and agent_validator is not None:
                        agent_validator(uow.session, agent_id, owner_id)
                    if pre_commit_guard is not None:
                        pre_commit_guard()
                    conversation.agent_id = agent_id
                    uow.flush()
                    uow.commit()
                    return conversation
            except IntegrityError as exc:
                raise ConflictError(
                    "Conversation agent binding conflicted with a concurrent state change."
                ) from exc

        return await asyncio.to_thread(_update_agent_tx)

    async def archive_conversation(
        self,
        *,
        conversation_id: uuid.UUID,
        owner_id: uuid.UUID,
    ) -> Conversation:
        """Archive an owned active conversation."""

        def _archive_tx() -> Conversation:
            with create_unit_of_work(self._db_manager) as uow:
                self._require_active_owner(uow.session, owner_id)
                conversation = ConversationRepository(uow.session).get_for_owner(
                    conversation_id,
                    owner_id,
                )
                if conversation is None:
                    raise NotFoundError(
                        "Conversation was not found.",
                        details={"entity": "Conversation"},
                    )
                if conversation.status == "archived":
                    raise ConflictError("Conversation is already archived.")

                conversation.status = "archived"
                conversation.archived_at = utc_now()
                uow.flush()
                uow.commit()
                return conversation

        conversation = await asyncio.to_thread(_archive_tx)

        await self._publish_after_commit(
            ConversationArchivedEvent(
                conversation_id=conversation.id,
                owner_id=owner_id,
                source="communication",
            )
        )
        return conversation

    async def unarchive_conversation(
        self,
        *,
        conversation_id: uuid.UUID,
        owner_id: uuid.UUID,
    ) -> Conversation:
        """Restore an owned archived conversation back to ``active``."""

        def _unarchive_tx() -> Conversation:
            with create_unit_of_work(self._db_manager) as uow:
                self._require_active_owner(uow.session, owner_id)
                conversation = ConversationRepository(uow.session).get_for_owner(
                    conversation_id,
                    owner_id,
                )
                if conversation is None:
                    raise NotFoundError(
                        "Conversation was not found.",
                        details={"entity": "Conversation"},
                    )
                if conversation.status != "archived":
                    raise ConflictError("Only archived conversations can be unarchived.")

                conversation.status = "active"
                conversation.archived_at = None
                uow.flush()
                uow.commit()
                return conversation

        conversation = await asyncio.to_thread(_unarchive_tx)

        await self._publish_after_commit(
            ConversationUnarchivedEvent(
                conversation_id=conversation.id,
                owner_id=owner_id,
                source="communication",
            )
        )
        return conversation

    async def soft_delete_conversation(
        self,
        *,
        conversation_id: uuid.UUID,
        owner_id: uuid.UUID,
    ) -> Conversation:
        """Soft-delete an owned non-deleted conversation."""

        def _delete_tx() -> Conversation:
            with create_unit_of_work(self._db_manager) as uow:
                self._require_active_owner(uow.session, owner_id)
                conversation = ConversationRepository(uow.session).get_for_owner(
                    conversation_id,
                    owner_id,
                )
                if conversation is None:
                    raise NotFoundError(
                        "Conversation was not found.",
                        details={"entity": "Conversation"},
                    )

                conversation.status = "deleted"
                conversation.archived_at = None
                conversation.deleted_at = utc_now()
                uow.flush()
                uow.commit()
                return conversation

        conversation = await asyncio.to_thread(_delete_tx)

        await self._publish_after_commit(
            ConversationDeletedEvent(
                conversation_id=conversation.id,
                owner_id=owner_id,
                source="communication",
            )
        )
        return conversation

    async def _append_message(
        self,
        *,
        conversation_id: uuid.UUID,
        owner_id: uuid.UUID,
        role: MessageRole,
        sender_user_id: uuid.UUID | None,
        content: str,
        metadata: Mapping[str, Any] | None,
    ) -> Message:
        validated_content = validate_message_content(content)
        validated_metadata = validate_metadata(metadata)

        def _append_tx() -> Message:
            try:
                with create_unit_of_work(self._db_manager) as uow:
                    self._require_active_owner(uow.session, owner_id)
                    convo_repo = ConversationRepository(uow.session)
                    conversation = convo_repo.get_for_owner(
                        conversation_id,
                        owner_id,
                        for_update=True,
                    )
                    if conversation is None:
                        raise NotFoundError(
                            "Conversation was not found.",
                            details={"entity": "Conversation"},
                        )
                    if conversation.status != "active":
                        raise ConflictError(
                            "Messages can only be added to active conversations."
                        )

                    msg_repo = MessageRepository(uow.session)
                    next_seq = msg_repo.get_next_sequence_number(conversation.id)
                    created = msg_repo.add(
                        Message(
                            conversation_id=conversation.id,
                            sender_user_id=sender_user_id,
                            role=role,
                            content=validated_content,
                            sequence_number=next_seq,
                            metadata_json=validated_metadata,
                        ),
                        flush=True,
                    )
                    conversation.last_message_at = created.created_at
                    uow.flush()
                    uow.commit()
                    return created
            except IntegrityError as exc:
                raise ConflictError(
                    "Message could not be persisted due to a state conflict."
                ) from exc

        message = await asyncio.to_thread(_append_tx)

        await self._publish_after_commit(
            MessageCreatedEvent(
                message_id=message.id,
                conversation_id=conversation_id,
                owner_id=owner_id,
                role=role,
                sequence_number=message.sequence_number,
                source="communication",
            )
        )
        return message

    async def append_user_message(
        self,
        *,
        conversation_id: uuid.UUID,
        owner_id: uuid.UUID,
        content: str,
        metadata: Mapping[str, Any] | None = None,
    ) -> Message:
        """Append a ``user`` message authored by ``owner_id`` to an owned active conversation."""
        return await self._append_message(
            conversation_id=conversation_id,
            owner_id=owner_id,
            role="user",
            sender_user_id=owner_id,
            content=content,
            metadata=metadata,
        )

    def lock_active_conversation_in_session(
        self,
        session: Session,
        *,
        conversation_id: uuid.UUID,
        owner_id: uuid.UUID,
    ) -> Conversation:
        """Lock an owned active conversation inside an active caller ``Session``."""
        self._require_active_owner(session, owner_id)
        conversation = ConversationRepository(session).get_for_owner(
            conversation_id,
            owner_id,
            for_update=True,
        )
        if conversation is None:
            raise NotFoundError(
                "Conversation was not found.",
                details={"entity": "Conversation"},
            )
        if conversation.status != "active":
            raise ConflictError("Messages can only be added to active conversations.")
        return conversation

    def inspect_active_conversation_in_session(
        self,
        session: Session,
        *,
        conversation_id: uuid.UUID,
        owner_id: uuid.UUID,
        history_limit: int = 50,
    ) -> tuple[Conversation, tuple[Message, ...]]:
        """Read-only validation and history snapshot for an owned active conversation."""
        self._require_active_owner(session, owner_id)
        conversation = ConversationRepository(session).get_for_owner(
            conversation_id,
            owner_id,
            for_update=False,
        )
        if conversation is None:
            raise NotFoundError(
                "Conversation was not found.",
                details={"entity": "Conversation"},
            )
        if conversation.status != "active":
            raise ConflictError("Messages can only be added to active conversations.")
        if history_limit < 1:
            raise ValidationError(
                "History limit must be at least 1.",
                details={"field": "history_limit"},
            )
        history = MessageRepository(session).list_recent_for_conversation(
            conversation.id,
            limit=history_limit,
        )
        return conversation, history

    def append_user_message_and_load_history_in_session(
        self,
        session: Session,
        *,
        conversation: Conversation,
        owner_id: uuid.UUID,
        validated_content: str,
        validated_metadata: dict[str, Any],
        history_limit: int = 50,
    ) -> tuple[Message, tuple[Message, ...]]:
        """Persist a validated user message and load bounded history inside ``session``.

        Preconditions:
            - ``session`` is an active SQLAlchemy session managed by the caller.
            - The caller has verified active ownership and row-locked ``conversation``
              in the same transaction via ``lock_active_conversation_in_session()``.
        """
        if conversation.owner_id != owner_id:
            raise NotFoundError(
                "Conversation was not found.",
                details={"entity": "Conversation"},
            )
        if conversation.status != "active":
            raise ConflictError("Messages can only be added to active conversations.")
        if history_limit < 1:
            raise ValidationError(
                "History limit must be at least 1.",
                details={"field": "history_limit"},
            )
        msg_repo = MessageRepository(session)
        next_seq = msg_repo.get_next_sequence_number(conversation.id)
        created = msg_repo.add(
            Message(
                conversation_id=conversation.id,
                sender_user_id=owner_id,
                role="user",
                content=validated_content,
                sequence_number=next_seq,
                metadata_json=validated_metadata,
            ),
            flush=True,
        )
        conversation.last_message_at = created.created_at
        session.flush()

        history = msg_repo.list_recent_for_conversation(
            conversation.id,
            limit=history_limit,
            up_to_sequence=created.sequence_number,
        )
        return created, history

    async def publish_message_created(
        self,
        *,
        message: Message,
        owner_id: uuid.UUID,
    ) -> None:
        """Publish post-commit ``MessageCreatedEvent`` safely after Tx A commits."""
        await self._publish_after_commit(
            MessageCreatedEvent(
                message_id=message.id,
                conversation_id=message.conversation_id,
                owner_id=owner_id,
                role=cast(MessageRole, message.role),
                sequence_number=message.sequence_number,
                source="communication",
            )
        )

    async def append_user_message_and_load_history(
        self,
        *,
        conversation_id: uuid.UUID,
        owner_id: uuid.UUID,
        content: str,
        metadata: Mapping[str, Any] | None = None,
        history_limit: int = 50,
    ) -> tuple[Message, tuple[Message, ...]]:
        """Atomically persist a user message and load bounded recent history up to it.

        Commits and closes the ``UnitOfWork`` before returning so callers never hold
        a database connection open across external inference calls.
        """
        validated_content = validate_message_content(content)
        validated_metadata = validate_metadata(metadata)
        if history_limit < 1:
            raise ValidationError(
                "History limit must be at least 1.",
                details={"field": "history_limit"},
            )

        def _append_and_load_tx() -> tuple[Message, tuple[Message, ...]]:
            try:
                with create_unit_of_work(self._db_manager) as uow:
                    conversation = self.lock_active_conversation_in_session(
                        uow.session,
                        conversation_id=conversation_id,
                        owner_id=owner_id,
                    )
                    created, history = self.append_user_message_and_load_history_in_session(
                        uow.session,
                        conversation=conversation,
                        owner_id=owner_id,
                        validated_content=validated_content,
                        validated_metadata=validated_metadata,
                        history_limit=history_limit,
                    )
                    uow.commit()
                    return created, history
            except IntegrityError as exc:
                raise ConflictError(
                    "Message could not be persisted due to a state conflict."
                ) from exc

        message, history = await asyncio.to_thread(_append_and_load_tx)
        await self.publish_message_created(message=message, owner_id=owner_id)
        return message, history

    async def append_generated_message(
        self,
        *,
        conversation_id: uuid.UUID,
        owner_id: uuid.UUID,
        role: InternalMessageRole,
        content: str,
        metadata: Mapping[str, Any] | None = None,
    ) -> Message:
        """Internal domain entry point for ``assistant``, ``system``, or ``tool`` messages.

        Not exposed on public user-facing endpoints; enforces ``sender_user_id=None``
        while preserving parent row locking, monotonic sequencing, and post-commit events.
        """
        if role not in _INTERNAL_MESSAGE_ROLES:
            raise ValidationError(
                "Generated messages must use role 'assistant', 'system', or 'tool'.",
                details={"field": "role"},
            )
        return await self._append_message(
            conversation_id=conversation_id,
            owner_id=owner_id,
            role=role,
            sender_user_id=None,
            content=content,
            metadata=metadata,
        )

    def list_messages(
        self,
        *,
        conversation_id: uuid.UUID,
        owner_id: uuid.UUID,
        page: PageRequest | None = None,
    ) -> Page[Message]:
        """List bounded pages of messages for an owned non-deleted conversation."""
        with create_unit_of_work(self._db_manager) as uow:
            self._require_active_owner(uow.session, owner_id)
            conversation = ConversationRepository(uow.session).get_for_owner(
                conversation_id,
                owner_id,
            )
            if conversation is None:
                raise NotFoundError(
                    "Conversation was not found.",
                    details={"entity": "Conversation"},
                )
            result = MessageRepository(uow.session).list_for_conversation(
                conversation.id,
                page=page,
            )
            for item in result.items:
                uow.session.expunge(item)
            return result

    async def set_message_feedback(
        self,
        *,
        conversation_id: uuid.UUID,
        owner_id: uuid.UUID,
        message_id: uuid.UUID,
        rating: Literal["like", "dislike"] | None,
        reason: str | None = None,
    ) -> Message:
        """Persist or clear feedback metadata on an owned assistant message."""
        if rating is not None and rating not in ("like", "dislike"):
            raise ValidationError(
                "Feedback rating must be 'like', 'dislike', or null.",
                details={"field": "rating"},
            )
        normalized_reason = reason.strip() if isinstance(reason, str) and reason.strip() else None

        def _feedback_tx() -> Message:
            with create_unit_of_work(self._db_manager) as uow:
                self._require_active_owner(uow.session, owner_id)
                conversation = ConversationRepository(uow.session).get_for_owner(
                    conversation_id,
                    owner_id,
                    for_update=True,
                )
                if conversation is None:
                    raise NotFoundError(
                        "Conversation was not found.",
                        details={"entity": "Conversation"},
                    )
                msg_repo = MessageRepository(uow.session)
                message = msg_repo.get_for_conversation(message_id, conversation.id)
                if message is None:
                    raise NotFoundError(
                        "Message was not found.",
                        details={"entity": "Message"},
                    )
                if message.role != "assistant":
                    raise ConflictError(
                        "Feedback can only be recorded on assistant responses."
                    )

                updated_meta = dict(message.metadata_json or {})
                if rating is None:
                    updated_meta.pop("feedback", None)
                else:
                    feedback_entry: dict[str, Any] = {
                        "rating": rating,
                        "updated_at": utc_now().isoformat(),
                    }
                    if normalized_reason is not None:
                        feedback_entry["reason"] = normalized_reason[:500]
                    updated_meta["feedback"] = feedback_entry

                try:
                    message.metadata_json = validate_metadata(updated_meta)
                except ValidationError:
                    # Preserve user feedback even when diagnostic trace fields fill the 16 KB cap.
                    for trim_key in ("execution_trace", "turn_metrics", "cognitive_plan"):
                        if trim_key in updated_meta:
                            updated_meta.pop(trim_key, None)
                    message.metadata_json = validate_metadata(updated_meta)
                flag_modified(message, "metadata_json")
                uow.flush()
                uow.commit()
                return message

        return await asyncio.to_thread(_feedback_tx)

    async def update_user_message(
        self,
        *,
        conversation_id: uuid.UUID,
        owner_id: uuid.UUID,
        message_id: uuid.UUID,
        content: str,
        pre_commit_guard: Callable[[], None] | None = None,
    ) -> Message:
        """Edit an owned user message inside an active conversation."""
        validated_content = validate_message_content(content)

        def _edit_tx() -> Message:
            with create_unit_of_work(self._db_manager) as uow:
                conversation = self.lock_active_conversation_in_session(
                    uow.session,
                    conversation_id=conversation_id,
                    owner_id=owner_id,
                )
                if pre_commit_guard is not None:
                    pre_commit_guard()

                msg_repo = MessageRepository(uow.session)
                message = msg_repo.get_for_conversation(message_id, conversation.id)
                if message is None:
                    raise NotFoundError(
                        "Message was not found.",
                        details={"entity": "Message"},
                    )
                if message.role != "user" or message.sender_user_id != owner_id:
                    raise ConflictError(
                        "Only your own user messages can be edited."
                    )

                updated_meta = dict(message.metadata_json or {})
                updated_meta["edited"] = True
                updated_meta["edited_at"] = utc_now().isoformat()

                message.content = validated_content
                try:
                    message.metadata_json = validate_metadata(updated_meta)
                except ValidationError:
                    # Preserve user feedback even when diagnostic trace fields fill the 16 KB cap.
                    for trim_key in ("execution_trace", "turn_metrics", "cognitive_plan"):
                        if trim_key in updated_meta:
                            updated_meta.pop(trim_key, None)
                    message.metadata_json = validate_metadata(updated_meta)
                flag_modified(message, "metadata_json")
                uow.flush()
                uow.commit()
                return message

        return await asyncio.to_thread(_edit_tx)

    async def delete_message(
        self,
        *,
        conversation_id: uuid.UUID,
        owner_id: uuid.UUID,
        message_id: uuid.UUID,
        truncate_following: bool = False,
        pre_commit_guard: Callable[[], None] | None = None,
    ) -> int:
        """Delete a single message (or branch from it) in an owned active conversation."""

        def _delete_tx() -> int:
            with create_unit_of_work(self._db_manager) as uow:
                conversation = self.lock_active_conversation_in_session(
                    uow.session,
                    conversation_id=conversation_id,
                    owner_id=owner_id,
                )
                if pre_commit_guard is not None:
                    pre_commit_guard()

                msg_repo = MessageRepository(uow.session)
                message = msg_repo.get_for_conversation(message_id, conversation.id)
                if message is None:
                    raise NotFoundError(
                        "Message was not found.",
                        details={"entity": "Message"},
                    )

                if truncate_following:
                    deleted_count = msg_repo.delete_from_sequence(
                        conversation.id,
                        message.sequence_number,
                    )
                else:
                    msg_repo.delete_message_instance(message)
                    deleted_count = 1

                uow.flush()
                latest = msg_repo.get_latest_for_conversation(conversation.id)
                conversation.last_message_at = latest.created_at if latest is not None else None
                uow.flush()
                uow.commit()
                return deleted_count

        return await asyncio.to_thread(_delete_tx)


__all__ = [
    "ConversationService",
    "DEFAULT_CONVERSATION_TITLE",
    "InternalMessageRole",
    "MAX_CONVERSATION_TITLE_LENGTH",
    "MAX_MESSAGE_CONTENT_LENGTH",
    "MAX_METADATA_BYTES",
    "MAX_METADATA_DEPTH",
    "MAX_METADATA_KEYS",
    "normalize_conversation_title",
    "validate_message_content",
    "validate_metadata",
]
