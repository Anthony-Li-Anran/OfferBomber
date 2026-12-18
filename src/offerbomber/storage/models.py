"""OfferBomber v1.0 8-table core ORM models."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class DateTimeUTC(DateTime):  # type: ignore[misc]
    """UTC DateTime (naive UTC stored consistently in SQLite)."""

    cache_ok = True

    def __init__(self) -> None:
        super().__init__(timezone=True)


class UserProfile(Base):
    """Single local-user profile & portal quick-copy card (id=1 singleton by default)."""

    __tablename__ = "user_profile"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), default="", server_default="", nullable=False)
    phone: Mapped[str] = mapped_column(String(64), default="", server_default="", nullable=False)
    email: Mapped[str] = mapped_column(String(200), default="", server_default="", nullable=False)
    school: Mapped[str] = mapped_column(String(200), default="", server_default="", nullable=False)
    major: Mapped[str] = mapped_column(String(200), default="", server_default="", nullable=False)
    degree: Mapped[str] = mapped_column(String(100), default="", server_default="", nullable=False)
    graduation_year: Mapped[str] = mapped_column(
        String(32), default="", server_default="", nullable=False
    )
    target_roles: Mapped[str] = mapped_column(
        Text, default="[]", server_default="[]", nullable=False
    )
    target_cities: Mapped[str] = mapped_column(
        Text, default="[]", server_default="[]", nullable=False
    )
    self_intro: Mapped[str] = mapped_column(
        Text, default="", server_default="", nullable=False
    )
    links: Mapped[str] = mapped_column(
        Text, default="{}", server_default="{}", nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTimeUTC,
        server_default=func.current_timestamp(),
        onupdate=func.current_timestamp(),
        nullable=False,
    )


class Resume(Base):
    """1-N PDF resume library."""

    __tablename__ = "resumes"
    __table_args__ = (
        UniqueConstraint("file_sha256", name="uq_resume_sha256"),
        Index("ix_resumes_file_sha256", "file_sha256"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    label: Mapped[str] = mapped_column(String(200), nullable=False)
    file_name: Mapped[str] = mapped_column(String(300), nullable=False)
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    file_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    extracted_text: Mapped[str] = mapped_column(
        Text, default="", server_default="", nullable=False
    )
    tags: Mapped[str] = mapped_column(Text, default="[]", server_default="[]", nullable=False)
    is_default: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTimeUTC, server_default=func.current_timestamp(), nullable=False
    )


class Job(Base):
    """Deduplicated job master table."""

    __tablename__ = "jobs"
    __table_args__ = (
        UniqueConstraint("dedup_key", name="uq_job_dedup_key"),
        Index("ix_jobs_dedup_key", "dedup_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(400), nullable=False)
    company: Mapped[str] = mapped_column(String(200), index=True, nullable=False)
    location: Mapped[str | None] = mapped_column(String(200), nullable=True)
    job_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    channel: Mapped[str] = mapped_column(
        String(20), default="portal", server_default="portal", index=True, nullable=False
    )
    apply_email: Mapped[str | None] = mapped_column(String(200), nullable=True)
    apply_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    email_subject_rule: Mapped[str | None] = mapped_column(Text, nullable=True)
    description: Mapped[str] = mapped_column(
        Text, default="", server_default="", nullable=False
    )
    source_type: Mapped[str] = mapped_column(
        String(50), default="manual", server_default="manual", nullable=False
    )
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    external_id: Mapped[str | None] = mapped_column(String(300), nullable=True)
    dedup_key: Mapped[str] = mapped_column(String(64), nullable=False)
    match_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    match_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    recommended_resume_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("resumes.id", ondelete="SET NULL"), nullable=True
    )
    stage: Mapped[str] = mapped_column(
        String(30), default="NEW", server_default="NEW", index=True, nullable=False
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTimeUTC, server_default=func.current_timestamp(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTimeUTC,
        server_default=func.current_timestamp(),
        onupdate=func.current_timestamp(),
        nullable=False,
    )


class Application(Base):
    """Drafts, approved sends, SMTP audit records, and manual portal logs."""

    __tablename__ = "applications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("jobs.id", ondelete="CASCADE"), index=True, nullable=False
    )
    channel: Mapped[str] = mapped_column(String(20), nullable=False)
    resume_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("resumes.id", ondelete="SET NULL"), nullable=True
    )
    email_account_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("email_accounts.id", ondelete="SET NULL"), nullable=True
    )
    recipient_email: Mapped[str | None] = mapped_column(String(200), nullable=True)
    recipient_evidence: Mapped[str | None] = mapped_column(Text, nullable=True)
    subject: Mapped[str | None] = mapped_column(String(500), nullable=True)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        String(30), default="DRAFT", server_default="DRAFT", index=True, nullable=False
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    message_id: Mapped[str | None] = mapped_column(String(300), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTimeUTC, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTimeUTC, server_default=func.current_timestamp(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_app_idempotency_key"),
        Index(
            "uq_app_active_job_recipient",
            job_id,
            func.lower(recipient_email),
            unique=True,
            sqlite_where=text(
                "channel = 'email' "
                "AND status IN ('SENDING', 'SENT', 'UNKNOWN_DELIVERY') "
                "AND recipient_email IS NOT NULL "
                "AND recipient_email != ''"
            ),
        ),
    )


class EmailAccount(Base):
    """Mailbox metadata only (never stores passwords or authorization codes)."""

    __tablename__ = "email_accounts"
    __table_args__ = (UniqueConstraint("address", name="uq_email_account_address"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    address: Mapped[str] = mapped_column(String(200), nullable=False)
    preset: Mapped[str] = mapped_column(String(40), default="", server_default="", nullable=False)
    imap_host: Mapped[str] = mapped_column(
        String(200), default="", server_default="", nullable=False
    )
    imap_port: Mapped[int] = mapped_column(Integer, default=993, server_default="993", nullable=False)
    imap_security: Mapped[str] = mapped_column(
        String(20), default="ssl", server_default="ssl", nullable=False
    )
    smtp_host: Mapped[str] = mapped_column(
        String(200), default="", server_default="", nullable=False
    )
    smtp_port: Mapped[int] = mapped_column(Integer, default=465, server_default="465", nullable=False)
    smtp_security: Mapped[str] = mapped_column(
        String(20), default="ssl", server_default="ssl", nullable=False
    )
    auth_method: Mapped[str] = mapped_column(
        String(40), default="app_password", server_default="app_password", nullable=False
    )
    credential_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    last_uidvalidity: Mapped[str] = mapped_column(
        String(64), default="", server_default="", nullable=False
    )
    last_synced_uid: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    is_default: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTimeUTC, server_default=func.current_timestamp(), nullable=False
    )


class EmailMessage(Base):
    """Synced inbound replies, classification results, and human review queue state."""

    __tablename__ = "email_messages"
    __table_args__ = (
        UniqueConstraint("email_account_id", "message_id", name="uq_email_msg_account_msgid"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email_account_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("email_accounts.id", ondelete="CASCADE"), index=True, nullable=False
    )
    uid: Mapped[int | None] = mapped_column(Integer, nullable=True)
    message_id: Mapped[str | None] = mapped_column(String(300), nullable=True)
    in_reply_to: Mapped[str | None] = mapped_column(String(300), nullable=True)
    sender: Mapped[str | None] = mapped_column(String(300), nullable=True)
    subject: Mapped[str | None] = mapped_column(String(500), nullable=True)
    snippet: Mapped[str | None] = mapped_column(Text, nullable=True)
    body_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    received_at: Mapped[datetime | None] = mapped_column(DateTimeUTC, nullable=True)
    category: Mapped[str | None] = mapped_column(String(60), index=True, nullable=True)
    confidence: Mapped[float] = mapped_column(
        Float, default=0.0, server_default="0.0", nullable=False
    )
    needs_human_review: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", index=True, nullable=False
    )
    matched_job_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("jobs.id", ondelete="SET NULL"), index=True, nullable=True
    )
    review_status: Mapped[str] = mapped_column(
        String(30), default="PENDING", server_default="PENDING", index=True, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTimeUTC, server_default=func.current_timestamp(), nullable=False
    )


class StatusEvent(Base):
    """Full stage transition timeline for every job."""

    __tablename__ = "status_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("jobs.id", ondelete="CASCADE"), index=True, nullable=False
    )
    from_stage: Mapped[str | None] = mapped_column(String(30), nullable=True)
    to_stage: Mapped[str] = mapped_column(String(30), nullable=False)
    trigger: Mapped[str] = mapped_column(String(30), nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTimeUTC, server_default=func.current_timestamp(), nullable=False
    )


class AppSetting(Base):
    """Lightweight runtime key-value settings."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(150), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
