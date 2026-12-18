"""Tests for v1.0 config, AppContext, 8-table schema, and packaged Alembic migrations."""

from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config as AlembicConfig
from pydantic import ValidationError
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError

from offerbomber import __version__
from offerbomber.app import AppContext
from offerbomber.config import Settings, load_settings, write_default_config
from offerbomber.core.dedup import compute_dedup_key
from offerbomber.storage.base import _sqlite_path_to_url, make_engine, run_migrations
from offerbomber.storage.models import (
    Application,
    AppSetting,
    EmailAccount,
    EmailMessage,
    Job,
    Resume,
    StatusEvent,
    UserProfile,
)

EXPECTED_TABLES = {
    "user_profile",
    "resumes",
    "jobs",
    "applications",
    "email_accounts",
    "email_messages",
    "status_events",
    "app_settings",
}


def test_version_is_v1():
    assert __version__ == "1.0.0"


def test_config_example_loads_and_validates(settings: Settings):
    assert settings.app.name == "OfferBomber"
    assert settings.app.timezone == "Asia/Shanghai"
    assert settings.app.ui_host == "127.0.0.1"
    assert settings.app.ui_port == 8765
    assert settings.applications.daily_send_limit == 30
    assert settings.applications.send_interval_seconds == 8.0
    assert settings.applications.require_recipient_evidence is True
    assert settings.email.allow_insecure_local is False
    assert settings.storage.db_path == ".offerbomber/offerbomber.db"
    assert settings.storage.resumes_dir == ".offerbomber/resumes"


def test_write_default_config_fallback_and_no_overwrite(tmp_path: Path, monkeypatch):
    cfg_path = tmp_path / "sub" / "config.yaml"
    # Force fallback when repo config.example.yaml is treated as absent
    real_is_file = Path.is_file

    def fake_is_file(self: Path) -> bool:
        if self.name == "config.example.yaml":
            return False
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_file", fake_is_file)
    written = write_default_config(cfg_path)
    assert written == cfg_path
    loaded = load_settings(cfg_path)
    assert loaded.app.ui_host == "127.0.0.1"
    assert loaded.applications.daily_send_limit == 30

    with pytest.raises(FileExistsError):
        write_default_config(cfg_path)


def test_invalid_timezone_rejected(tmp_path: Path):
    cfg = tmp_path / "bad.yaml"
    cfg.write_text("app:\n  timezone: Invalid/Zone_XYZ\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        load_settings(cfg)


def test_alembic_upgrade_and_downgrade(tmp_path: Path):
    db_path = tmp_path / "alembic_cycle.db"
    repo_root = Path(__file__).resolve().parents[1]
    cfg = AlembicConfig(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "src" / "offerbomber" / "migrations"))
    cfg.set_main_option("sqlalchemy.url", _sqlite_path_to_url(db_path))

    command.upgrade(cfg, "head")
    engine = make_engine(db_path)
    try:
        tables = set(inspect(engine).get_table_names())
        assert tables == EXPECTED_TABLES | {"alembic_version"}
    finally:
        engine.dispose()

    command.downgrade(cfg, "base")
    engine = make_engine(db_path)
    try:
        tables = set(inspect(engine).get_table_names())
        assert tables == {"alembic_version"}
    finally:
        engine.dispose()


def test_packaged_run_migrations_from_outside_repo(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db_path = tmp_path / "outside" / "offerbomber.db"
    run_migrations(db_path)
    engine = make_engine(db_path)
    try:
        tables = set(inspect(engine).get_table_names())
        assert tables == EXPECTED_TABLES | {"alembic_version"}
    finally:
        engine.dispose()


def test_app_context_and_sqlite_pragmas(tmp_path: Path, monkeypatch):
    cfg_dir = tmp_path / "workspace"
    other_cwd = tmp_path / "other_cwd"
    other_cwd.mkdir(parents=True, exist_ok=True)
    cfg_path = cfg_dir / "config.yaml"
    write_default_config(cfg_path)

    monkeypatch.chdir(other_cwd)
    ctx = AppContext.from_config(cfg_path)
    try:
        expected_db = (cfg_dir / ".offerbomber" / "offerbomber.db").resolve()
        expected_resumes = (cfg_dir / ".offerbomber" / "resumes").resolve()
        assert ctx.config_path == cfg_path.resolve()
        assert ctx.db_path == expected_db
        assert ctx.resumes_dir == expected_resumes
        assert ctx.settings.storage.db_path == str(expected_db)
        assert ctx.settings.storage.resumes_dir == str(expected_resumes)
        with ctx.session() as s:
            fk = s.execute(text("PRAGMA foreign_keys")).scalar_one()
            busy = s.execute(text("PRAGMA busy_timeout")).scalar_one()
            assert fk == 1
            assert busy == 5000
        assert expected_db.exists()
        assert not (other_cwd / ".offerbomber").exists()
    finally:
        ctx.close()


@pytest.mark.parametrize("blocking_status", ["SENDING", "SENT", "UNKNOWN_DELIVERY"])
def test_partial_unique_index_blocks_duplicate_active_send(
    migrated_session_factory, blocking_status: str
):
    with migrated_session_factory() as s:
        job = Job(
            title="后端实习生",
            company="字节跳动",
            channel="email",
            apply_email="hr@bytedance.com",
            dedup_key=compute_dedup_key("字节跳动", "后端实习生"),
        )
        s.add(job)
        s.flush()

        # Multiple DRAFT/FAILED rows are allowed
        s.add(
            Application(
                job_id=job.id,
                channel="email",
                recipient_email="HR@ByteDance.com",
                status="DRAFT",
            )
        )
        s.add(
            Application(
                job_id=job.id,
                channel="email",
                recipient_email="hr@bytedance.com",
                status="FAILED",
            )
        )
        s.flush()

        # First blocking status succeeds
        s.add(
            Application(
                job_id=job.id,
                channel="email",
                recipient_email="hr@bytedance.com",
                status=blocking_status,
            )
        )
        s.commit()

        # Second active/sent record for same (job_id, case-insensitive recipient) must fail
        s.add(
            Application(
                job_id=job.id,
                channel="email",
                recipient_email="HR@BYTEDANCE.COM",
                status="SENT",
            )
        )
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()


def test_core_8_tables_crud_and_cascade(migrated_session_factory):
    with migrated_session_factory() as s:
        profile = UserProfile(id=1, name="张三", email="zhangsan@example.com")
        resume = Resume(
            label="后端简历",
            file_name="resume.pdf",
            file_path="/tmp/resume.pdf",
            file_sha256="a" * 64,
            extracted_text="Python FastAPI",
            is_default=True,
        )
        acct = EmailAccount(address="me@qq.com", preset="qq", credential_ref="OFFERBOMBER_QQ")
        s.add_all([profile, resume, acct])
        s.flush()

        job = Job(
            title="Python 后端实习",
            company="测试科技",
            channel="both",
            recommended_resume_id=resume.id,
            dedup_key=compute_dedup_key("测试科技", "Python 后端实习"),
        )
        s.add(job)
        s.flush()

        s.add(StatusEvent(job_id=job.id, from_stage=None, to_stage="NEW", trigger="system"))
        s.add(
            EmailMessage(
                email_account_id=acct.id,
                message_id="msg-1@qq.com",
                matched_job_id=job.id,
                category="INTERVIEW_INVITATION",
                confidence=0.9,
            )
        )
        s.add(AppSetting(key="daily_send_limit", value="30"))
        s.commit()

        # Deleting job cascades status_events and sets matched_job_id to NULL
        s.delete(job)
        s.commit()
        assert s.execute(select(StatusEvent)).scalars().all() == []
        msg = s.execute(select(EmailMessage)).scalar_one()
        assert msg.matched_job_id is None

        # Duplicate email_message for same (account_id, message_id) raises IntegrityError
        s.add(EmailMessage(email_account_id=acct.id, message_id="msg-1@qq.com"))
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()
