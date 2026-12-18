"""Application context: config + database engine/session factory."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from .config import Settings, load_settings
from .storage.base import make_engine, make_session_factory


def _is_sqlite_uri_or_memory(value: str) -> bool:
    return value == ":memory:" or value.startswith("sqlite://")


class AppContext:
    def __init__(self, settings: Settings, *, config_path: str | Path | None = None) -> None:
        self.config_path: Path | None = Path(config_path).resolve() if config_path else None
        base_dir = self.config_path.parent if self.config_path is not None else Path.cwd()

        raw_db = str(settings.storage.db_path)
        if _is_sqlite_uri_or_memory(raw_db):
            self.db_path: Path | None = None
        else:
            db_p = Path(raw_db)
            if not db_p.is_absolute():
                db_p = (base_dir / db_p).resolve()
                if self.config_path is not None:
                    settings.storage.db_path = str(db_p)
            self.db_path = db_p

        resumes_p = Path(settings.storage.resumes_dir)
        if not resumes_p.is_absolute():
            resumes_p = (base_dir / resumes_p).resolve()
            if self.config_path is not None:
                settings.storage.resumes_dir = str(resumes_p)
        self.resumes_dir: Path = resumes_p

        self.settings = settings
        self.engine = make_engine(settings.storage.db_path)
        self.sessions: sessionmaker[Session] = make_session_factory(self.engine)

    def session(self) -> Session:
        return self.sessions()

    @classmethod
    def from_config(cls, path: str | Path) -> AppContext:
        resolved = Path(path).resolve()
        return cls(load_settings(resolved), config_path=resolved)

    def close(self) -> None:
        self.engine.dispose()


def resolve_db_path(settings: Settings) -> str:
    return str(settings.storage.db_path)
