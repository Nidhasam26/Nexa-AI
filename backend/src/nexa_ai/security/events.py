"""Privacy-safe domain events for the Nexa-AI identity domain.

Events carry only identifiers and lifecycle state transitions — never raw email
addresses or other personally identifiable information.
"""

import uuid
from dataclasses import dataclass
from typing import ClassVar

from nexa_ai.core.events import BaseEvent
from nexa_ai.security.models import UserStatus


@dataclass(frozen=True, slots=True, kw_only=True)
class UserCreatedEvent(BaseEvent):
    """Emitted after a new ``User`` record has been committed."""

    event_type: ClassVar[str] = "security.user.created"

    user_id: uuid.UUID
    status: UserStatus = "active"


@dataclass(frozen=True, slots=True, kw_only=True)
class UserStatusChangedEvent(BaseEvent):
    """Emitted after a ``User`` lifecycle status transition has been committed."""

    event_type: ClassVar[str] = "security.user.status_changed"

    user_id: uuid.UUID
    previous_status: UserStatus
    new_status: UserStatus


__all__ = ["UserCreatedEvent", "UserStatusChangedEvent"]
