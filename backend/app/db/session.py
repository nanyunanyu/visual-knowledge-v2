"""PostgreSQL engine, session management, and advisory lock helpers."""
from __future__ import annotations

import os
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Iterator

from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker

ROOT = Path(__file__).resolve().parents[3]
load_dotenv(ROOT / ".env")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def database_url() -> str:
    value = os.getenv("DATABASE_URL")
    if not value:
        raise RuntimeError("DATABASE_URL is required")
    url = make_url(value)
    if url.get_backend_name() != "postgresql":
        raise RuntimeError("DATABASE_URL must use PostgreSQL")
    return url.set(drivername="postgresql+psycopg").render_as_string(hide_password=False)


@lru_cache(maxsize=16)
def _engine_for(pid: int, url: str) -> Engine:
    return create_engine(url, pool_pre_ping=True, pool_size=6, max_overflow=6, pool_timeout=15)


def engine() -> Engine:
    return _engine_for(os.getpid(), database_url())


def reset_engine() -> None:
    _engine_for.cache_clear()


@contextmanager
def db_session() -> Iterator[Session]:
    """Provide a transactional SQLAlchemy Session with automatic commit/rollback."""
    factory = sessionmaker(bind=engine(), expire_on_commit=False)
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def advisory_lock(session: Session, *keys: str) -> None:
    """Acquire deterministic transaction-scoped PostgreSQL advisory locks in sorted order."""
    for key in sorted({k for k in keys if k}):
        session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key})
