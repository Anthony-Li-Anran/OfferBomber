"""release 0.5.0rc1: durable weekly quota and grant profile binding

Revision ID: d2e3f4a5b6c7
Revises: c1d2e3f4a5b6

Adds the columns required by the real AUTO executor. Uses batch mode so an
existing SQLite database is rebuilt without losing application data.
"""

from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path

from alembic import op
import sqlalchemy as sa

import offerbomber.storage.models  # noqa: F401 - DateTimeUTC

revision = "d2e3f4a5b6c7"
down_revision = "c1d2e3f4a5b6"
branch_labels = None
depends_on = None


def _inspector():
    return sa.inspect(op.get_bind())


def _has_table(name: str) -> bool:
    return _inspector().has_table(name)


def _has_column(table: str, name: str) -> bool:
    return _has_table(table) and any(c["name"] == name for c in _inspector().get_columns(table))


def _backup_sqlite() -> None:
    bind = op.get_bind()
    engine = getattr(bind, "engine", bind)
    url = str(engine.url)
    if not url.startswith("sqlite"):
        return
    raw = engine.url.database or ""
    if raw in {"", ":memory:"}:
        return
    path = Path(raw)
    if not path.is_file():
        return
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    shutil.copy2(path, path.with_name(f"{path.name}.rc1-backup-{stamp}"))


def upgrade() -> None:
    _backup_sqlite()
    with op.batch_alter_table("automation_states", recreate="always") as batch:
        if not _has_column("automation_states", "sent_week"):
            batch.add_column(sa.Column("sent_week", sa.Integer(), nullable=False, default=0))
        if not _has_column("automation_states", "week_start"):
            batch.add_column(sa.Column("week_start", sa.String(10)))
    with op.batch_alter_table("application_drafts", recreate="always") as batch:
        if not _has_column("application_drafts", "profile_id"):
            batch.add_column(sa.Column("profile_id", sa.Integer()))


def downgrade() -> None:
    with op.batch_alter_table("application_drafts", recreate="always") as batch:
        if _has_column("application_drafts", "profile_id"):
            batch.drop_column("profile_id")
    with op.batch_alter_table("automation_states", recreate="always") as batch:
        if _has_column("automation_states", "week_start"):
            batch.drop_column("week_start")
        if _has_column("automation_states", "sent_week"):
            batch.drop_column("sent_week")
