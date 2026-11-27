"""phase4-6 general-purpose job hunting agent

Revision ID: a7c3f90b1d24
Revises: 9f2a1c7d4e83
Create Date: 2026-11-20 22:30:00.000000

Adds user-scoped search campaigns, mailbox metadata (no plaintext credentials),
reply templates, application drafts, single-row automation control and discovery
run statistics. The migration is idempotent because older databases were
bootstrapped by in-process create(checkfirst=True) calls.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

import offerbomber.storage.models  # noqa: F401 - DateTimeUTC type

revision = "a7c3f90b1d24"
down_revision = "9f2a1c7d4e83"
branch_labels = None
depends_on = None


def _dt() -> sa.types.TypeEngine:
    return sa.DateTime(timezone=True)


def _has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def _has_index(table: str, name: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    return inspector.has_table(table) and any(
        idx["name"] == name for idx in inspector.get_indexes(table)
    )


def upgrade() -> None:
    if not _has_table("search_profiles"):
        op.create_table(
            "search_profiles",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.String(100), nullable=False, default="default"),
            sa.Column("name", sa.String(150), nullable=False),
            sa.Column("criteria", sa.Text(), nullable=False),
            sa.Column("enabled", sa.Boolean(), nullable=False, default=True),
            sa.Column("created_at", _dt(), server_default=sa.func.current_timestamp(), nullable=False),
            sa.Column("updated_at", _dt(), server_default=sa.func.current_timestamp(), nullable=False),
        )
    if not _has_index("search_profiles", "ix_search_profiles_user"):
        op.create_index("ix_search_profiles_user", "search_profiles", ["user_id"])

    if not _has_table("email_accounts"):
        op.create_table(
            "email_accounts",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.String(100), nullable=False, default="default"),
            sa.Column("provider", sa.String(50), nullable=False),
            sa.Column("email", sa.String(300), nullable=False),
            sa.Column("credential_ref", sa.String(300)),
            sa.Column("status", sa.String(30), nullable=False, default="DISCONNECTED"),
            sa.Column("scopes", sa.Text()),
            sa.Column("last_synced_at", _dt()),
            sa.Column("created_at", _dt(), server_default=sa.func.current_timestamp(), nullable=False),
            sa.Column("updated_at", _dt(), server_default=sa.func.current_timestamp(), nullable=False),
            sa.UniqueConstraint("user_id", "email", name="uq_email_account_user_email"),
        )

    if not _has_table("email_templates"):
        op.create_table(
            "email_templates",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.String(100), nullable=False, default="default"),
            sa.Column("name", sa.String(150), nullable=False),
            sa.Column("category", sa.String(60), nullable=False),
            sa.Column("subject", sa.String(300), nullable=False, default=""),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column("language", sa.String(20), nullable=False, default=""),
            sa.Column("created_at", _dt(), server_default=sa.func.current_timestamp(), nullable=False),
            sa.Column("updated_at", _dt(), server_default=sa.func.current_timestamp(), nullable=False),
        )

    if not _has_table("application_drafts"):
        op.create_table(
            "application_drafts",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.String(100), nullable=False, default="default"),
            sa.Column("application_id", sa.Integer(), nullable=False),
            sa.Column("channel", sa.String(40), nullable=False),
            sa.Column("recipient", sa.String(300), nullable=False, default=""),
            sa.Column("subject", sa.String(500), nullable=False, default=""),
            sa.Column("body", sa.Text(), nullable=False, default=""),
            sa.Column("resume_version_id", sa.Integer()),
            sa.Column("attachment_path", sa.Text()),
            sa.Column("confirmation_token", sa.String(200)),
            sa.Column("payload_hash", sa.String(64)),
            sa.Column("status", sa.String(30), nullable=False, default="READY"),
            sa.Column("created_at", _dt(), server_default=sa.func.current_timestamp(), nullable=False),
            sa.Column("updated_at", _dt(), server_default=sa.func.current_timestamp(), nullable=False),
            sa.ForeignKeyConstraint(["application_id"], ["applications.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["resume_version_id"], ["resume_versions.id"]),
        )
    for index in ("ix_app_drafts_user", "ix_app_drafts_token", "ix_app_drafts_hash"):
        if not _has_index("application_drafts", index):
            column = {
                "ix_app_drafts_user": "user_id",
                "ix_app_drafts_token": "confirmation_token",
                "ix_app_drafts_hash": "payload_hash",
            }[index]
            op.create_index(index, "application_drafts", [column])

    if not _has_table("automation_states"):
        op.create_table(
            "automation_states",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.String(100), nullable=False, unique=True),
            sa.Column("paused", sa.Boolean(), nullable=False, default=True),
            sa.Column("mode", sa.String(20), nullable=False, default="MANUAL"),
            sa.Column("max_per_day", sa.Integer(), nullable=False, default=0),
            sa.Column("sent_today", sa.Integer(), nullable=False, default=0),
            sa.Column("counter_date", sa.String(10)),
            sa.Column("created_at", _dt(), server_default=sa.func.current_timestamp(), nullable=False),
            sa.Column("updated_at", _dt(), server_default=sa.func.current_timestamp(), nullable=False),
        )

    if not _has_table("discovery_runs"):
        op.create_table(
            "discovery_runs",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.String(100), nullable=False, default="default"),
            sa.Column("profile_id", sa.Integer()),
            sa.Column("stats", sa.Text(), nullable=False),
            sa.Column("created_at", _dt(), server_default=sa.func.current_timestamp(), nullable=False),
            sa.Column("updated_at", _dt(), server_default=sa.func.current_timestamp(), nullable=False),
            sa.ForeignKeyConstraint(["profile_id"], ["search_profiles.id"], ondelete="SET NULL"),
        )


def downgrade() -> None:
    for table in (
        "discovery_runs", "automation_states", "application_drafts",
        "email_templates", "email_accounts", "search_profiles",
    ):
        if _has_table(table):
            op.drop_table(table)
