"""SQLAlchemy engine/session factory, declarative base, and Alembic runner."""

from __future__ import annotations

from collections.abc import Generator
from importlib import resources
from pathlib import Path

from alembic import command
from alembic.config import Config as AlembicConfig
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    pass


def _sqlite_path_to_url(db_path: str | Path) -> str:
    raw = str(db_path)
    if raw in {":memory:", "sqlite:///:memory:"}:
        return "sqlite:///:memory:"
    if raw.startswith("sqlite:///"):
        file_part = raw[len("sqlite:///") :]
        if file_part and file_part != ":memory:":
            p = Path(file_part)
            if not p.is_absolute():
                p = (Path.cwd() / p).resolve()
            p.parent.mkdir(parents=True, exist_ok=True)
            return f"sqlite:///{p.as_posix()}"
        return raw
    path = Path(raw)
    if not path.is_absolute():
        path = (Path.cwd() / path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{path.as_posix()}"


def make_engine(db_path: str | Path, *, echo: bool = False) -> Engine:
    url = _sqlite_path_to_url(db_path)
    connect_args: dict[str, object] = {}
    if url.startswith("sqlite"):
        connect_args = {"check_same_thread": False, "timeout": 30}
    engine = create_engine(url, echo=echo, future=True, connect_args=connect_args)

    if url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record):  # type: ignore[no-untyped-def]
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.close()

    return engine


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


def session_scope(factory: sessionmaker[Session]) -> Generator[Session, None, None]:
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def run_migrations(db_path: str | Path, *, revision: str = "head") -> None:
    """Run packaged Alembic migrations against *db_path* from any working directory."""
    migrations_traversable = resources.files("offerbomber") / "migrations"
    url = _sqlite_path_to_url(db_path)
    with resources.as_file(migrations_traversable) as migrations_dir:
        cfg = AlembicConfig()
        cfg.set_main_option("script_location", str(migrations_dir))
        cfg.set_main_option("sqlalchemy.url", url)
        command.upgrade(cfg, revision)
