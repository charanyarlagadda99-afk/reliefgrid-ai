import os
from collections.abc import Generator
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.config import get_settings


class Base(DeclarativeBase):
    """Declarative base for all SQLAlchemy ORM models."""


def normalize_database_url(raw_url: str) -> str:
    """
    Normalize SQLite or PostgreSQL connection URLs for SQLAlchemy 2.x + psycopg3:
    - Rewrites postgres:// and postgresql:// to postgresql+psycopg://.
    - Enforces sslmode=require for remote managed PostgreSQL hosts (e.g., Neon) if unset.
    """
    url = raw_url.strip()
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://") :]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://") :]

    if url.startswith("postgresql"):
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        params = dict(parse_qsl(parsed.query, keep_blank_values=True))
        if host not in {"localhost", "127.0.0.1", "::1"} and "sslmode" not in params:
            params["sslmode"] = "require"
            url = urlunparse(parsed._replace(query=urlencode(params)))
    return url


def is_pooled_postgres_url(url: str) -> bool:
    """Return True when URL targets a managed PgBouncer/Neon transaction pooler host."""
    normalized = normalize_database_url(url)
    if not normalized.startswith("postgresql"):
        return False
    host = (urlparse(normalized).hostname or "").lower()
    return "-pooler." in host or host.endswith("-pooler") or host.startswith("pooler.")


def _make_engine(database_url: str | None = None):
    settings = get_settings()
    url = normalize_database_url(database_url or settings.effective_database_url)
    is_sqlite = url.startswith("sqlite")
    is_vercel = os.environ.get("VERCEL") == "1" or bool(os.environ.get("VERCEL_ENV"))
    is_pooled_pg = is_pooled_postgres_url(url)

    engine_kwargs: dict = {"future": True}
    if is_sqlite:
        engine_kwargs["connect_args"] = {"check_same_thread": False}
        engine_kwargs["pool_pre_ping"] = True
    elif is_vercel or is_pooled_pg:
        # Serverless & Neon -pooler (transaction mode): disable client pooling and psycopg server-side prepares
        engine_kwargs["poolclass"] = NullPool
        engine_kwargs["connect_args"] = {
            "prepare_threshold": None,
            "connect_timeout": 10,
        }
    else:
        engine_kwargs["pool_pre_ping"] = True
        engine_kwargs["pool_size"] = 5
        engine_kwargs["max_overflow"] = 5
        engine_kwargs["connect_args"] = {"connect_timeout": 10}

    eng = create_engine(url, **engine_kwargs)

    if is_sqlite:
        @event.listens_for(eng, "connect")
        def _set_sqlite_pragmas(dbapi_conn, _connection_record):
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA foreign_keys=ON;")
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA busy_timeout=5000;")
            cursor.close()

    return eng


engine = _make_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def configure_database(database_url: str) -> None:
    """Rebind engine and SessionLocal (for tests and dynamic environment reconfiguration)."""
    global engine
    if engine is not None:
        engine.dispose()
    engine = _make_engine(database_url)
    SessionLocal.configure(bind=engine)


def dispose_database() -> None:
    """Dispose active SQLAlchemy connection pool cleanly."""
    if engine is not None:
        engine.dispose()


def init_db() -> None:
    """Create all database tables if they do not exist."""
    import app.models  # noqa: F401

    Base.metadata.create_all(bind=engine)


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
