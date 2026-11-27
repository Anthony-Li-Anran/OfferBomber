"""phase4.1 provider-agnostic email, isolation and reliable delivery

Revision ID: c1d2e3f4a5b6
Revises: a7c3f90b1d24
Create Date: 2026-11-27 18:00:00.000000

Backs up the SQLite file before altering it, adds user/account scope to all
business tables, and creates the durable email sync/send/grant ledgers.
"""

from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path

from alembic import op
import sqlalchemy as sa

import offerbomber.storage.models  # noqa: F401 - DateTimeUTC

revision = "c1d2e3f4a5b6"
down_revision = "a7c3f90b1d24"
branch_labels = None
depends_on = None

DT = offerbomber.storage.models.DateTimeUTC


def _inspector():
    return sa.inspect(op.get_bind())


def _has_table(name: str) -> bool:
    return _inspector().has_table(name)


def _has_column(table: str, name: str) -> bool:
    return _has_table(table) and any(c["name"] == name for c in _inspector().get_columns(table))


def _has_index(table: str, name: str) -> bool:
    return _has_table(table) and any(i["name"] == name for i in _inspector().get_indexes(table))


def _unique_constraints(table: str) -> list[dict]:
    if not _has_table(table):
        return []
    return list(_inspector().get_unique_constraints(table))


def _drop_unique_by_columns(batch_op, table: str, columns: set[str]) -> None:
    for constraint in _unique_constraints(table):
        if set(constraint.get("column_names") or ()) == columns:
            name = constraint.get("name")
            if name:
                batch_op.drop_constraint(name, type_="unique")


def _add(batch_op, table: str, name: str, column: sa.Column) -> None:
    if not _has_column(table, name):
        batch_op.add_column(column)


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
    target = path.with_name(f"{path.name}.phase41-backup-{stamp}")
    shutil.copy2(path, target)


def _create_new_tables() -> None:
    if not _has_table("email_sync_cursors"):
        op.create_table(
            "email_sync_cursors",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.String(100), nullable=False, default="default"),
            sa.Column("account_id", sa.Integer(), nullable=False),
            sa.Column("folder", sa.String(120), nullable=False, default="INBOX"),
            sa.Column("uid_validity", sa.String(80), nullable=False, default=""),
            sa.Column("uid_next", sa.Integer(), nullable=False, default=1),
            sa.Column("history_id", sa.String(120), nullable=False, default=""),
            sa.Column("cursor_updated_at", sa.String(40)),
            sa.Column("created_at", DT(), server_default=sa.func.current_timestamp(), nullable=False),
            sa.Column("updated_at", DT(), server_default=sa.func.current_timestamp(), nullable=False),
            sa.UniqueConstraint("user_id", "account_id", "folder", name="uq_email_cursor"),
            sa.ForeignKeyConstraint(["account_id"], ["email_accounts.id"], ondelete="CASCADE"),
        )

    if not _has_table("email_send_records"):
        op.create_table(
            "email_send_records",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.String(100), nullable=False, default="default"),
            sa.Column("account_id", sa.Integer()),
            sa.Column("application_id", sa.Integer()),
            sa.Column("recipient", sa.String(300), nullable=False),
            sa.Column("subject", sa.String(500), nullable=False, default=""),
            sa.Column("approved_payload_hash", sa.String(64), nullable=False),
            sa.Column("attachment_sha256", sa.String(64)),
            sa.Column("rfc_message_id", sa.String(300)),
            sa.Column("idempotency_key", sa.String(200), nullable=False),
            sa.Column("send_status", sa.String(40), nullable=False),
            sa.Column("attempt_count", sa.Integer(), nullable=False, default=0),
            sa.Column("last_error", sa.Text()),
            sa.Column("verified_at", DT()),
            sa.Column("created_at", DT(), server_default=sa.func.current_timestamp(), nullable=False),
            sa.Column("updated_at", DT(), server_default=sa.func.current_timestamp(), nullable=False),
            sa.UniqueConstraint("user_id", "idempotency_key", name="uq_email_send_idem"),
            sa.ForeignKeyConstraint(["account_id"], ["email_accounts.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["application_id"], ["applications.id"], ondelete="SET NULL"),
        )

    if not _has_table("automation_grants"):
        op.create_table(
            "automation_grants",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("grant_id", sa.String(120), nullable=False),
            sa.Column("user_id", sa.String(100), nullable=False, default="default"),
            sa.Column("account_id", sa.Integer(), nullable=False),
            sa.Column("profile_id", sa.Integer()),
            sa.Column("channel", sa.String(40), nullable=False),
            sa.Column("scope", sa.Text(), nullable=False, default="{}"),
            sa.Column("daily_limit", sa.Integer(), nullable=False, default=0),
            sa.Column("weekly_limit", sa.Integer(), nullable=False, default=0),
            sa.Column("max_per_company", sa.Integer(), nullable=False, default=1),
            sa.Column("expires_at", DT()),
            sa.Column("revoked_at", DT()),
            sa.Column("created_at", DT(), server_default=sa.func.current_timestamp(), nullable=False),
            sa.Column("updated_at", DT(), server_default=sa.func.current_timestamp(), nullable=False),
            sa.UniqueConstraint(
                "user_id", "account_id", "profile_id", "channel", name="uq_automation_grant_scope"
            ),
            sa.ForeignKeyConstraint(["account_id"], ["email_accounts.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["profile_id"], ["search_profiles.id"], ondelete="SET NULL"),
        )


def upgrade() -> None:
    _backup_sqlite()
    _create_new_tables()

    with op.batch_alter_table("companies", recreate="always") as batch_op:
        _add(batch_op, "companies", "verification_status", sa.Column("verification_status", sa.String(30), nullable=False, server_default="UNVERIFIED"))
        _add(batch_op, "companies", "verification_evidence", sa.Column("verification_evidence", sa.Text()))
        _add(batch_op, "companies", "verified_at", sa.Column("verified_at", DT()))
        _add(batch_op, "companies", "failure_count", sa.Column("failure_count", sa.Integer(), nullable=False, server_default="0"))
        if not _has_index("companies", "ix_companies_verification"):
            batch_op.create_index("ix_companies_verification", ["verification_status"])

    with op.batch_alter_table("email_accounts", recreate="always") as batch_op:
        _add(batch_op, "email_accounts", "preset", sa.Column("preset", sa.String(50), nullable=False, server_default=""))
        _add(batch_op, "email_accounts", "incoming_config", sa.Column("incoming_config", sa.Text()))
        _add(batch_op, "email_accounts", "outgoing_config", sa.Column("outgoing_config", sa.Text()))
        _add(batch_op, "email_accounts", "auth_method", sa.Column("auth_method", sa.String(40), nullable=False, server_default="app_password"))
        _add(batch_op, "email_accounts", "is_default", sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()))
        _add(batch_op, "email_accounts", "send_enabled", sa.Column("send_enabled", sa.Boolean(), nullable=False, server_default=sa.true()))
        _add(batch_op, "email_accounts", "receive_enabled", sa.Column("receive_enabled", sa.Boolean(), nullable=False, server_default=sa.true()))

    with op.batch_alter_table("applications", recreate="always") as batch_op:
        _add(batch_op, "applications", "user_id", sa.Column("user_id", sa.String(100), nullable=False, server_default="default"))
        _add(batch_op, "applications", "account_id", sa.Column("account_id", sa.Integer()))
        _drop_unique_by_columns(batch_op, "applications", {"job_id"})
        _drop_unique_by_columns(batch_op, "applications", {"idempotency_key"})
        if not any(c.get("name") == "uq_application_user_job" for c in _unique_constraints("applications")):
            batch_op.create_unique_constraint("uq_application_user_job", ["user_id", "job_id"])
        if not any(c.get("name") == "uq_application_user_idem" for c in _unique_constraints("applications")):
            batch_op.create_unique_constraint("uq_application_user_idem", ["user_id", "idempotency_key"])
        if not _has_index("applications", "ix_applications_user"):
            batch_op.create_index("ix_applications_user", ["user_id"])
        if not _has_index("applications", "ix_applications_account"):
            batch_op.create_index("ix_applications_account", ["account_id"])

    with op.batch_alter_table("application_events", recreate="always") as batch_op:
        _add(batch_op, "application_events", "user_id", sa.Column("user_id", sa.String(100), nullable=False, server_default="default"))
        if not _has_index("application_events", "ix_app_events_user"):
            batch_op.create_index("ix_app_events_user", ["user_id"])

    with op.batch_alter_table("email_messages", recreate="always") as batch_op:
        _add(batch_op, "email_messages", "user_id", sa.Column("user_id", sa.String(100), nullable=False, server_default="default"))
        _add(batch_op, "email_messages", "account_id", sa.Column("account_id", sa.Integer(), nullable=False, server_default="1"))
        _add(batch_op, "email_messages", "provider", sa.Column("provider", sa.String(50), nullable=False, server_default="imap_smtp"))
        _add(batch_op, "email_messages", "rfc_message_id", sa.Column("rfc_message_id", sa.String(300)))
        _add(batch_op, "email_messages", "in_reply_to", sa.Column("in_reply_to", sa.String(300)))
        _add(batch_op, "email_messages", "references_header", sa.Column("references_header", sa.Text()))
        _add(batch_op, "email_messages", "needs_review", sa.Column("needs_review", sa.Boolean(), nullable=False, server_default=sa.false()))
        _drop_unique_by_columns(batch_op, "email_messages", {"provider_message_id"})
        if not any(c.get("name") == "uq_email_account_provider_id" for c in _unique_constraints("email_messages")):
            batch_op.create_unique_constraint("uq_email_account_provider_id", ["account_id", "provider_message_id"])
        if not _has_index("email_messages", "ix_email_user_app"):
            batch_op.create_index("ix_email_user_app", ["user_id", "application_id"])
        if not _has_index("email_messages", "ix_email_rfc_message_id"):
            batch_op.create_index("ix_email_rfc_message_id", ["rfc_message_id"])

    with op.batch_alter_table("email_threads", recreate="always") as batch_op:
        _add(batch_op, "email_threads", "user_id", sa.Column("user_id", sa.String(100), nullable=False, server_default="default"))
        _add(batch_op, "email_threads", "account_id", sa.Column("account_id", sa.Integer(), nullable=False, server_default="1"))
        _drop_unique_by_columns(batch_op, "email_threads", {"provider_thread_id"})
        if not any(c.get("name") == "uq_thread_account_provider" for c in _unique_constraints("email_threads")):
            batch_op.create_unique_constraint("uq_thread_account_provider", ["account_id", "provider_thread_id"])
        if not _has_index("email_threads", "ix_email_threads_user"):
            batch_op.create_index("ix_email_threads_user", ["user_id"])

    with op.batch_alter_table("recruitment_events", recreate="always") as batch_op:
        _add(batch_op, "recruitment_events", "user_id", sa.Column("user_id", sa.String(100), nullable=False, server_default="default"))
        _add(batch_op, "recruitment_events", "evidence_message_id", sa.Column("evidence_message_id", sa.Integer()))
        if not _has_index("recruitment_events", "ix_revents_user_app"):
            batch_op.create_index("ix_revents_user_app", ["user_id", "application_id"])

    with op.batch_alter_table("tasks", recreate="always") as batch_op:
        _add(batch_op, "tasks", "user_id", sa.Column("user_id", sa.String(100), nullable=False, server_default="default"))
        _add(batch_op, "tasks", "schedule_key", sa.Column("schedule_key", sa.String(200)))
        _add(batch_op, "tasks", "interval_minutes", sa.Column("interval_minutes", sa.Integer()))
        _drop_unique_by_columns(batch_op, "tasks", {"task_id"})
        _drop_unique_by_columns(batch_op, "tasks", {"idempotency_key"})
        if not any(c.get("name") == "uq_task_user_id" for c in _unique_constraints("tasks")):
            batch_op.create_unique_constraint("uq_task_user_id", ["user_id", "task_id"])
        if not any(c.get("name") == "uq_task_user_idem" for c in _unique_constraints("tasks")):
            batch_op.create_unique_constraint("uq_task_user_idem", ["user_id", "idempotency_key"])
        if not _has_index("tasks", "ix_tasks_user_status"):
            batch_op.create_index("ix_tasks_user_status", ["user_id", "status"])
        if not _has_index("tasks", "ix_tasks_schedule_key"):
            batch_op.create_index("ix_tasks_schedule_key", ["schedule_key"])

    with op.batch_alter_table("notifications", recreate="always") as batch_op:
        _add(batch_op, "notifications", "user_id", sa.Column("user_id", sa.String(100), nullable=False, server_default="default"))
        if not _has_index("notifications", "ix_notifications_user"):
            batch_op.create_index("ix_notifications_user", ["user_id"])

    with op.batch_alter_table("application_drafts", recreate="always") as batch_op:
        _add(batch_op, "application_drafts", "account_id", sa.Column("account_id", sa.Integer()))
        _add(batch_op, "application_drafts", "attachment_sha256", sa.Column("attachment_sha256", sa.String(64)))
        if not any(c.get("name") == "uq_draft_user_app_status" for c in _unique_constraints("application_drafts")):
            batch_op.create_unique_constraint(
                "uq_draft_user_app_status", ["user_id", "application_id", "status"]
            )

    with op.batch_alter_table("discovery_runs", recreate="always") as batch_op:
        _add(batch_op, "discovery_runs", "run_type", sa.Column("run_type", sa.String(40), nullable=False, server_default="DISCOVERY"))
        _add(batch_op, "discovery_runs", "status", sa.Column("status", sa.String(30), nullable=False, server_default="RUNNING"))
        _add(batch_op, "discovery_runs", "source_url", sa.Column("source_url", sa.Text()))
        if not _has_index("discovery_runs", "ix_discovery_runs_user"):
            batch_op.create_index("ix_discovery_runs_user", ["user_id"])


def downgrade() -> None:
    for table in ("automation_grants", "email_send_records", "email_sync_cursors"):
        if _has_table(table):
            op.drop_table(table)

    indexes = (
        ("companies", "ix_companies_verification"),
        ("applications", "ix_applications_user"),
        ("applications", "ix_applications_account"),
        ("application_events", "ix_app_events_user"),
        ("email_messages", "ix_email_user_app"),
        ("email_messages", "ix_email_rfc_message_id"),
        ("email_threads", "ix_email_threads_user"),
        ("recruitment_events", "ix_revents_user_app"),
        ("tasks", "ix_tasks_user_status"),
        ("tasks", "ix_tasks_schedule_key"),
        ("notifications", "ix_notifications_user"),
        ("discovery_runs", "ix_discovery_runs_user"),
    )
    for table, name in indexes:
        if _has_index(table, name):
            op.drop_index(name, table_name=table)

    constraints = {
        "applications": ("uq_application_user_job", "uq_application_user_idem"),
        "email_messages": ("uq_email_account_provider_id",),
        "email_threads": ("uq_thread_account_provider",),
        "tasks": ("uq_task_user_id", "uq_task_user_idem"),
        "application_drafts": ("uq_draft_user_app_status",),
    }

    reversals = (
        ("discovery_runs", ["source_url", "status", "run_type"]),
        ("application_drafts", ["attachment_sha256", "account_id"]),
        ("notifications", ["user_id"]),
        ("tasks", ["interval_minutes", "schedule_key", "user_id"]),
        ("recruitment_events", ["evidence_message_id", "user_id"]),
        ("email_threads", ["account_id", "user_id"]),
        ("email_messages", ["needs_review", "references_header", "in_reply_to", "rfc_message_id", "provider", "account_id", "user_id"]),
        ("application_events", ["user_id"]),
        ("applications", ["account_id", "user_id"]),
        ("email_accounts", ["receive_enabled", "send_enabled", "is_default", "auth_method", "outgoing_config", "incoming_config", "preset"]),
        ("companies", ["failure_count", "verified_at", "verification_evidence", "verification_status"]),
    )
    for table, columns in reversals:
        if not _has_table(table):
            continue
        with op.batch_alter_table(table, recreate="always") as batch_op:
            for name in constraints.get(table, ()):
                if any(c.get("name") == name for c in _unique_constraints(table)):
                    batch_op.drop_constraint(name, type_="unique")
            for column in columns:
                if _has_column(table, column):
                    batch_op.drop_column(column)
