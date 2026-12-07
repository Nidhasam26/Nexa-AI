"""Explicit Unit-of-Work transaction and SQLAlchemy Session ownership boundary."""

import logging
from types import TracebackType

from sqlalchemy.orm import Session, sessionmaker

from nexa_ai.core.database import DatabaseManager

logger = logging.getLogger("nexa_ai.core.unit_of_work")


class UnitOfWork:
    """Manages a single database session and explicit transaction lifecycle.

    Changes staged through repositories are never committed automatically.
    Callers must invoke ``commit()`` explicitly; exiting the context without
    committing or raising an exception triggers a clean rollback before closing
    the session. When backed by a ``DatabaseManager``, session admission and
    exit are atomically tracked against shutdown quiescence.
    """

    def __init__(
        self,
        session_factory: sessionmaker[Session] | None = None,
        *,
        db_manager: DatabaseManager | None = None,
    ) -> None:
        if session_factory is None and db_manager is None:
            raise ValueError("UnitOfWork requires either session_factory or db_manager.")
        self._session_factory = session_factory
        self._db_manager = db_manager
        self._session: Session | None = None
        self._tracked = False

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
        if self._db_manager is not None:
            self._session = self._db_manager.open_tracked_session()
            self._tracked = True
        else:
            assert self._session_factory is not None
            self._session = self._session_factory()
            self._tracked = False
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        del exc_val, exc_tb
        session = self._session
        if session is None:
            return
        has_prior_error = exc_type is not None
        prior_error_name = exc_type.__name__ if exc_type is not None else None
        try:
            if exc_type is not None:
                try:
                    session.rollback()
                except Exception as rb_exc:
                    logger.warning(
                        "UnitOfWork rollback failed while handling prior exception",
                        extra={
                            "error_type": type(rb_exc).__name__,
                            "original_error_type": exc_type.__name__,
                        },
                    )
            elif session.in_transaction():
                try:
                    session.rollback()
                except Exception as rb_exc:
                    has_prior_error = True
                    prior_error_name = type(rb_exc).__name__
                    raise
        finally:
            try:
                if has_prior_error:
                    try:
                        session.close()
                    except Exception as close_exc:
                        logger.warning(
                            "UnitOfWork session close failed while handling prior exception",
                            extra={
                                "error_type": type(close_exc).__name__,
                                "original_error_type": prior_error_name,
                            },
                        )
                else:
                    session.close()
            finally:
                self._session = None
                if self._tracked and self._db_manager is not None:
                    self._tracked = False
                    self._db_manager.finish_tracked_session()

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
    """Create a shutdown-aware tracked UnitOfWork backed by ``db_manager``."""
    return UnitOfWork(db_manager=db_manager)
