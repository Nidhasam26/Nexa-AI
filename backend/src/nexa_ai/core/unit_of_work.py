"""Explicit Unit-of-Work transaction and SQLAlchemy Session ownership boundary."""

from types import TracebackType

from sqlalchemy.orm import Session, sessionmaker

from nexa_ai.core.database import DatabaseManager


class UnitOfWork:
    """Manages a single database session and explicit transaction lifecycle.

    Changes staged through repositories are never committed automatically.
    Callers must invoke ``commit()`` explicitly; exiting the context without
    committing or raising an exception triggers a clean rollback before closing
    the session.
    """

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory
        self._session: Session | None = None

    @property
    def session(self) -> Session:
        """Return the active SQLAlchemy Session inside a ``with`` block."""
        if self._session is None:
            raise RuntimeError(
                "UnitOfWork session is not active. Use 'with UnitOfWork(...) as uow:'."
            )
        return self._session

    @property
    def is_active(self) -> bool:
        """Return True while the UnitOfWork holds an open session."""
        return self._session is not None

    def __enter__(self) -> "UnitOfWork":
        if self._session is not None:
            raise RuntimeError("UnitOfWork is already active and cannot be re-entered.")
        self._session = self._session_factory()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        del exc_val, exc_tb
        if self._session is None:
            return
        try:
            if exc_type is not None or self._session.in_transaction():
                self._session.rollback()
        finally:
            self._session.close()
            self._session = None

    def flush(self) -> None:
        """Flush staged ORM changes to the database within the active transaction."""
        self.session.flush()

    def commit(self) -> None:
        """Commit the active transaction explicitly."""
        self.session.commit()

    def rollback(self) -> None:
        """Roll back the active transaction explicitly."""
        self.session.rollback()


def create_unit_of_work(db_manager: DatabaseManager) -> UnitOfWork:
    """Create a UnitOfWork backed by ``db_manager``'s configured session factory."""
    return UnitOfWork(db_manager.get_session_factory())
