"""OfferBomber v1.0 initial 8-table schema.

Revision ID: 0001_v1_initial_schema
Revises:
Create Date: 2026-12-18 00:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

import offerbomber.storage.models

revision = "0001_v1_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_profile",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=200), server_default="", nullable=False),
        sa.Column("phone", sa.String(length=64), server_default="", nullable=False),
        sa.Column("email", sa.String(length=200), server_default="", nullable=False),
        sa.Column("school", sa.String(length=200), server_default="", nullable=False),
        sa.Column("major", sa.String(length=200), server_default="", nullable=False),
        sa.Column("degree", sa.String(length=100), server_default="", nullable=False),
        sa.Column("graduation_year", sa.String(length=32), server_default="", nullable=False),
        sa.Column("target_roles", sa.Text(), server_default="[]", nullable=False),
        sa.Column("target_cities", sa.Text(), server_default="[]", nullable=False),
        sa.Column("self_intro", sa.Text(), server_default="", nullable=False),
        sa.Column("links", sa.Text(), server_default="{}", nullable=False),
        sa.Column(
            "updated_at",
            offerbomber.storage.models.DateTimeUTC(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "resumes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("label", sa.String(length=200), nullable=False),
        sa.Column("file_name", sa.String(length=300), nullable=False),
        sa.Column("file_path", sa.Text(), nullable=False),
        sa.Column("file_sha256", sa.String(length=64), nullable=False),
        sa.Column("extracted_text", sa.Text(), server_default="", nullable=False),
        sa.Column("tags", sa.Text(), server_default="[]", nullable=False),
        sa.Column("is_default", sa.Boolean(), server_default="0", nullable=False),
        sa.Column(
            "created_at",
            offerbomber.storage.models.DateTimeUTC(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("file_sha256", name="uq_resume_sha256"),
    )
    op.create_index("ix_resumes_file_sha256", "resumes", ["file_sha256"], unique=False)

    op.create_table(
        "email_accounts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("address", sa.String(length=200), nullable=False),
        sa.Column("preset", sa.String(length=40), server_default="", nullable=False),
        sa.Column("imap_host", sa.String(length=200), server_default="", nullable=False),
        sa.Column("imap_port", sa.Integer(), server_default="993", nullable=False),
        sa.Column("imap_security", sa.String(length=20), server_default="ssl", nullable=False),
        sa.Column("smtp_host", sa.String(length=200), server_default="", nullable=False),
        sa.Column("smtp_port", sa.Integer(), server_default="465", nullable=False),
        sa.Column("smtp_security", sa.String(length=20), server_default="ssl", nullable=False),
        sa.Column("auth_method", sa.String(length=40), server_default="app_password", nullable=False),
        sa.Column("credential_ref", sa.String(length=128), nullable=False),
        sa.Column("last_uidvalidity", sa.String(length=64), server_default="", nullable=False),
        sa.Column("last_synced_uid", sa.Integer(), server_default="0", nullable=False),
        sa.Column("is_default", sa.Boolean(), server_default="0", nullable=False),
        sa.Column(
            "created_at",
            offerbomber.storage.models.DateTimeUTC(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("address", name="uq_email_account_address"),
    )

    op.create_table(
        "jobs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=400), nullable=False),
        sa.Column("company", sa.String(length=200), nullable=False),
        sa.Column("location", sa.String(length=200), nullable=True),
        sa.Column("job_type", sa.String(length=50), nullable=True),
        sa.Column("channel", sa.String(length=20), server_default="portal", nullable=False),
        sa.Column("apply_email", sa.String(length=200), nullable=True),
        sa.Column("apply_url", sa.Text(), nullable=True),
        sa.Column("email_subject_rule", sa.Text(), nullable=True),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("source_type", sa.String(length=50), server_default="manual", nullable=False),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("external_id", sa.String(length=300), nullable=True),
        sa.Column("dedup_key", sa.String(length=64), nullable=False),
        sa.Column("match_score", sa.Float(), nullable=True),
        sa.Column("match_reason", sa.Text(), nullable=True),
        sa.Column("recommended_resume_id", sa.Integer(), nullable=True),
        sa.Column("stage", sa.String(length=30), server_default="NEW", nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            offerbomber.storage.models.DateTimeUTC(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            offerbomber.storage.models.DateTimeUTC(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["recommended_resume_id"], ["resumes.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("dedup_key", name="uq_job_dedup_key"),
    )
    op.create_index("ix_jobs_channel", "jobs", ["channel"], unique=False)
    op.create_index("ix_jobs_company", "jobs", ["company"], unique=False)
    op.create_index("ix_jobs_dedup_key", "jobs", ["dedup_key"], unique=False)
    op.create_index("ix_jobs_stage", "jobs", ["stage"], unique=False)

    op.create_table(
        "applications",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("job_id", sa.Integer(), nullable=False),
        sa.Column("channel", sa.String(length=20), nullable=False),
        sa.Column("resume_id", sa.Integer(), nullable=True),
        sa.Column("email_account_id", sa.Integer(), nullable=True),
        sa.Column("recipient_email", sa.String(length=200), nullable=True),
        sa.Column("recipient_evidence", sa.Text(), nullable=True),
        sa.Column("subject", sa.String(length=500), nullable=True),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=30), server_default="DRAFT", nullable=False),
        sa.Column("idempotency_key", sa.String(length=200), nullable=True),
        sa.Column("message_id", sa.String(length=300), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("sent_at", offerbomber.storage.models.DateTimeUTC(), nullable=True),
        sa.Column(
            "created_at",
            offerbomber.storage.models.DateTimeUTC(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["email_account_id"], ["email_accounts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["resume_id"], ["resumes.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key", name="uq_app_idempotency_key"),
    )
    op.create_index("ix_applications_job_id", "applications", ["job_id"], unique=False)
    op.create_index("ix_applications_status", "applications", ["status"], unique=False)
    op.execute(
        "CREATE UNIQUE INDEX uq_app_active_job_recipient "
        "ON applications (job_id, lower(recipient_email)) "
        "WHERE channel = 'email' "
        "AND status IN ('SENDING', 'SENT', 'UNKNOWN_DELIVERY') "
        "AND recipient_email IS NOT NULL "
        "AND recipient_email != ''"
    )

    op.create_table(
        "email_messages",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("email_account_id", sa.Integer(), nullable=False),
        sa.Column("uid", sa.Integer(), nullable=True),
        sa.Column("message_id", sa.String(length=300), nullable=True),
        sa.Column("in_reply_to", sa.String(length=300), nullable=True),
        sa.Column("sender", sa.String(length=300), nullable=True),
        sa.Column("subject", sa.String(length=500), nullable=True),
        sa.Column("snippet", sa.Text(), nullable=True),
        sa.Column("body_text", sa.Text(), nullable=True),
        sa.Column("received_at", offerbomber.storage.models.DateTimeUTC(), nullable=True),
        sa.Column("category", sa.String(length=60), nullable=True),
        sa.Column("confidence", sa.Float(), server_default="0.0", nullable=False),
        sa.Column("needs_human_review", sa.Boolean(), server_default="0", nullable=False),
        sa.Column("matched_job_id", sa.Integer(), nullable=True),
        sa.Column("review_status", sa.String(length=30), server_default="PENDING", nullable=False),
        sa.Column(
            "created_at",
            offerbomber.storage.models.DateTimeUTC(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["email_account_id"], ["email_accounts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["matched_job_id"], ["jobs.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("email_account_id", "message_id", name="uq_email_msg_account_msgid"),
    )
    op.create_index("ix_email_messages_category", "email_messages", ["category"], unique=False)
    op.create_index(
        "ix_email_messages_email_account_id", "email_messages", ["email_account_id"], unique=False
    )
    op.create_index(
        "ix_email_messages_matched_job_id", "email_messages", ["matched_job_id"], unique=False
    )
    op.create_index(
        "ix_email_messages_needs_human_review",
        "email_messages",
        ["needs_human_review"],
        unique=False,
    )
    op.create_index(
        "ix_email_messages_review_status", "email_messages", ["review_status"], unique=False
    )

    op.create_table(
        "status_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("job_id", sa.Integer(), nullable=False),
        sa.Column("from_stage", sa.String(length=30), nullable=True),
        sa.Column("to_stage", sa.String(length=30), nullable=False),
        sa.Column("trigger", sa.String(length=30), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            offerbomber.storage.models.DateTimeUTC(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_status_events_job_id", "status_events", ["job_id"], unique=False)

    op.create_table(
        "app_settings",
        sa.Column("key", sa.String(length=150), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("key"),
    )


def downgrade() -> None:
    op.drop_table("app_settings")
    op.drop_index("ix_status_events_job_id", table_name="status_events")
    op.drop_table("status_events")
    op.drop_index("ix_email_messages_review_status", table_name="email_messages")
    op.drop_index("ix_email_messages_needs_human_review", table_name="email_messages")
    op.drop_index("ix_email_messages_matched_job_id", table_name="email_messages")
    op.drop_index("ix_email_messages_email_account_id", table_name="email_messages")
    op.drop_index("ix_email_messages_category", table_name="email_messages")
    op.drop_table("email_messages")
    op.execute("DROP INDEX IF EXISTS uq_app_active_job_recipient")
    op.drop_index("ix_applications_status", table_name="applications")
    op.drop_index("ix_applications_job_id", table_name="applications")
    op.drop_table("applications")
    op.drop_index("ix_jobs_stage", table_name="jobs")
    op.drop_index("ix_jobs_dedup_key", table_name="jobs")
    op.drop_index("ix_jobs_company", table_name="jobs")
    op.drop_index("ix_jobs_channel", table_name="jobs")
    op.drop_table("jobs")
    op.drop_table("email_accounts")
    op.drop_index("ix_resumes_file_sha256", table_name="resumes")
    op.drop_table("resumes")
    op.drop_table("user_profile")
