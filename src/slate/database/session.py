import functools
from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import URL
from sqlalchemy import NullPool
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.orm import sessionmaker

from slate.config import Settings
from slate.config import get_settings
from slate.database import writer_settings  # noqa: F401  registers the listener that names each transaction's writer

# The connections one API process's pool holds: 5 kept open and up to 10 more opened under load.
# `connection_admission` admits as many requests at once, and docs/connection-admission.md says why.
POOL_SIZE = 5
POOL_OVERFLOW = 10
POOL_CONNECTIONS = POOL_SIZE + POOL_OVERFLOW


@functools.lru_cache(maxsize=4)
def cached_engine(db_uri: str, echo: bool) -> Engine:
    return create_engine(
        db_uri,
        echo=echo,
        pool_size=POOL_SIZE,
        max_overflow=POOL_OVERFLOW,
        pool_pre_ping=True,
        pool_recycle=5,
        connect_args={
            'keepalives': 1,
            'keepalives_idle': 30,
            'keepalives_interval': 10,
            'keepalives_count': 5,
        },
    )


@functools.lru_cache(maxsize=4)
def unpooled_engine(url: URL) -> Engine:
    """An engine that opens a connection for each session and closes it after, so it never waits on the request pool."""
    return create_engine(url, poolclass=NullPool)


def get_db_engine(settings: Settings) -> Engine:
    return cached_engine(settings.postgres.db_uri, settings.postgres.echo)


@contextmanager
def create_session(settings: Settings):
    """Get the SQLAlchemy session factory configured for the application."""
    SessionLocal = sessionmaker(bind=get_db_engine(settings), autoflush=False)
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


def get_sqlalchemy_session() -> Generator[Session]:
    """Return `sqlalchemy.orm.Session` with automatic cleanup.

    Use this for FastAPI dependency injection:

    >>> @router.get('/{id}/')
    >>> def read_label(id: int, session: Session = Depends(get_sqlalchemy_session)):
    >>>     return session.get(models.IssueLabel, id)
    """
    with create_session(get_settings()) as session:
        yield session
