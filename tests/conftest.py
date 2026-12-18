"""Shared pytest fixtures for OfferBomber v1.0."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.orm import sessionmaker

from offerbomber.config import Settings, load_settings
from offerbomber.storage.base import Base, make_engine, run_migrations


@pytest.fixture()
def settings() -> Settings:
    return load_settings(Path(__file__).resolve().parents[1] / "config.example.yaml")


@pytest.fixture()
def session_factory():
    engine = make_engine(":memory:")
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, expire_on_commit=False, future=True)
    engine.dispose()


@pytest.fixture()
def migrated_session_factory(tmp_path: Path):
    db_path = tmp_path / "test_v1.db"
    run_migrations(db_path)
    engine = make_engine(db_path)
    yield sessionmaker(bind=engine, expire_on_commit=False, future=True)
    engine.dispose()
