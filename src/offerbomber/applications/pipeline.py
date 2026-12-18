"""v1 batch application pipeline: drafts, human approval, rate-limited SMTP, and portal checklist."""

from __future__ import annotations

import contextlib
import random
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from email.utils import make_msgid
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from offerbomber.applications.email_provider import (
    AttachmentUnavailable,
    DeliveryUncertain,
    EmailProvider,
    PreparedMessage,
    ProviderUnavailable,
    RecipientNotVerified,
    is_valid_email,
    validate_pdf,
)
from offerbomber.applications.email_service import EmailService
from offerbomber.config import Settings
from offerbomber.core.dedup import sha256_of
from offerbomber.core.jobs_service import STAGES
from offerbomber.feedback.sync import STAGE_RANK
from offerbomber.storage.models import (
    Application,
    AppSetting,
    EmailAccount,
    EmailMessage,
    Job,
    Resume,
    StatusEvent,
)

_EDITABLE_DRAFT_STATUSES = {"DRAFT", "APPROVED", "FAILED"}
_ACTIVE_OR_SENT_STATUSES = ("SENDING", "SENT", "UNKNOWN_DELIVERY")
UNSET = object()
_SEND_CLAIM_LOCK = threading.Lock()


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class ApplicationPipeline:
    """Batch draft creation, explicit approval, rate-limited SMTP send, and portal tracking."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        settings: Settings,
        *,
        email_service: EmailService | None = None,
    ) -> None:
        self.sessions = sessions
        self.settings = settings
        self.email_service = email_service or EmailService(sessions, settings)

    # ---------------- settings ----------------

    def _read_setting(self, session: Session, key: str, default: str) -> str:
        row = session.get(AppSetting, key)
        return row.value if row is not None else default

    def _write_setting(self, session: Session, key: str, value: str) -> None:
        row = session.get(AppSetting, key)
        if row is None:
            session.add(AppSetting(key=key, value=value))
        else:
            row.value = value

    def get_settings(self) -> dict[str, Any]:
        with self.sessions() as session:
            limit_raw = self._read_setting(
                session, "daily_send_limit", str(self.settings.applications.daily_send_limit)
            )
            interval_raw = self._read_setting(
                session,
                "send_interval_seconds",
                str(self.settings.applications.send_interval_seconds),
            )
        try:
            daily_limit = max(0, int(limit_raw))
        except ValueError:
            daily_limit = self.settings.applications.daily_send_limit
        try:
            interval = max(0.0, float(interval_raw))
        except ValueError:
            interval = self.settings.applications.send_interval_seconds
        return {
            "ok": True,
            "daily_send_limit": daily_limit,
            "send_interval_seconds": interval,
        }

    def update_settings(
        self,
        *,
        daily_send_limit: int | None = None,
        send_interval_seconds: float | None = None,
    ) -> dict[str, Any]:
        if daily_send_limit is not None and int(daily_send_limit) < 0:
            return {"ok": False, "error": "invalid_limit", "message": "daily_send_limit must be >= 0"}
        if send_interval_seconds is not None and float(send_interval_seconds) < 0.0:
            return {
                "ok": False,
                "error": "invalid_interval",
                "message": "send_interval_seconds must be >= 0",
            }
        with self.sessions() as session:
            if daily_send_limit is not None:
                self._write_setting(session, "daily_send_limit", str(int(daily_send_limit)))
            if send_interval_seconds is not None:
                self._write_setting(
                    session, "send_interval_seconds", str(float(send_interval_seconds))
                )
            session.commit()
        return self.get_settings()

    # ---------------- helpers ----------------

    @staticmethod
    def _app_dict(
        row: Application,
        *,
        job: Job | None = None,
        resume: Resume | None = None,
    ) -> dict[str, Any]:
        return {
            "id": row.id,
            "job_id": row.job_id,
            "job_title": job.title if job is not None else "",
            "job_company": job.company if job is not None else "",
            "job_stage": job.stage if job is not None else "",
            "channel": row.channel,
            "resume_id": row.resume_id,
            "resume_label": resume.label if resume is not None else "",
            "resume_file_name": resume.file_name if resume is not None else "",
            "email_account_id": row.email_account_id,
            "recipient_email": row.recipient_email or "",
            "recipient_evidence": row.recipient_evidence or "",
            "subject": row.subject or "",
            "body": row.body or "",
            "status": row.status,
            "idempotency_key": row.idempotency_key or "",
            "message_id": row.message_id or "",
            "error_message": row.error_message or "",
            "sent_at": row.sent_at.isoformat() if row.sent_at else "",
            "created_at": row.created_at.isoformat() if row.created_at else "",
        }

    def _has_active_or_sent_duplicate(
        self,
        session: Session,
        *,
        job_id: int,
        recipient_email: str,
        exclude_app_id: int | None = None,
    ) -> bool:
        stmt = select(Application.id).where(
            Application.job_id == job_id,
            Application.channel == "email",
            func.lower(Application.recipient_email) == recipient_email.strip().lower(),
            Application.status.in_(_ACTIVE_OR_SENT_STATUSES),
        )
        if exclude_app_id is not None:
            stmt = stmt.where(Application.id != exclude_app_id)
        return session.execute(stmt.limit(1)).scalar_one_or_none() is not None

    def _default_resume_id(self, session: Session, job: Job) -> int | None:
        if job.recommended_resume_id is not None:
            return job.recommended_resume_id
        default_row = session.execute(
            select(Resume.id).where(Resume.is_default.is_(True)).limit(1)
        ).scalar_one_or_none()
        if default_row is not None:
            return int(default_row)
        any_row = session.execute(
            select(Resume.id).order_by(Resume.id.desc()).limit(1)
        ).scalar_one_or_none()
        return int(any_row) if any_row is not None else None

    def _resolve_sender_account(
        self, session: Session, account_id: int | None
    ) -> EmailAccount | None:
        if account_id is not None:
            return session.get(EmailAccount, account_id)
        acct = session.execute(
            select(EmailAccount).where(EmailAccount.is_default.is_(True)).limit(1)
        ).scalar_one_or_none()
        if acct is None:
            acct = session.execute(
                select(EmailAccount).order_by(EmailAccount.id).limit(1)
            ).scalar_one_or_none()
        return acct

    def _utc_day_start(self) -> datetime:
        tz = ZoneInfo(self.settings.app.timezone)
        local_now = datetime.now(tz)
        local_midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
        return local_midnight.astimezone(UTC).replace(tzinfo=None)

    def _sent_today_count(self, session: Session) -> int:
        day_start = self._utc_day_start()
        return int(
            session.execute(
                select(func.count(Application.id)).where(
                    Application.channel == "email",
                    Application.status == "SENT",
                    Application.sent_at.is_not(None),
                    Application.sent_at >= day_start,
                )
            ).scalar()
            or 0
        )

    # ---------------- drafts & approval ----------------

    def create_drafts(self, drafts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        created_or_updated = 0
        blocked_duplicates = 0
        errors: list[str] = []
        application_ids: list[int] = []

        with self.sessions() as session:
            for idx, item in enumerate(drafts):
                if not isinstance(item, Mapping):
                    errors.append(f"draft {idx}: expected dict")
                    continue
                try:
                    job_id = int(item["job_id"])
                except (KeyError, TypeError, ValueError):
                    errors.append(f"draft {idx}: missing or invalid job_id")
                    continue

                job = session.get(Job, job_id)
                if job is None:
                    errors.append(f"job {job_id}: not found")
                    continue

                recipient_email = str(item.get("recipient_email") or "").strip()
                if not is_valid_email(recipient_email):
                    errors.append(f"job {job_id}: invalid recipient_email '{recipient_email}'")
                    continue

                recipient_evidence = str(item.get("recipient_evidence") or "").strip()
                if not recipient_evidence:
                    errors.append(f"job {job_id}: missing recipient_evidence")
                    continue

                subject = str(item.get("subject") or "").strip()
                body = str(item.get("body") or "").strip()
                if not subject or not body:
                    errors.append(f"job {job_id}: subject and body are required")
                    continue

                raw_resume_id = item.get("resume_id")
                if raw_resume_id is not None and raw_resume_id != "":
                    try:
                        resume_id: int | None = int(raw_resume_id)
                    except (TypeError, ValueError):
                        errors.append(f"job {job_id}: invalid resume_id")
                        continue
                else:
                    resume_id = self._default_resume_id(session, job)

                if resume_id is not None:
                    resume = session.get(Resume, resume_id)
                    if resume is None:
                        errors.append(f"job {job_id}: resume {resume_id} not found")
                        continue
                    try:
                        validate_pdf(resume.file_path)
                    except AttachmentUnavailable as exc:
                        errors.append(f"job {job_id}: resume {resume_id} invalid ({exc})")
                        continue

                raw_acct_id = item.get("email_account_id")
                account_id: int | None = None
                if raw_acct_id is not None and raw_acct_id != "":
                    try:
                        account_id = int(raw_acct_id)
                    except (TypeError, ValueError):
                        errors.append(f"job {job_id}: invalid email_account_id")
                        continue
                    if session.get(EmailAccount, account_id) is None:
                        errors.append(f"job {job_id}: email_account {account_id} not found")
                        continue

                if self._has_active_or_sent_duplicate(
                    session, job_id=job_id, recipient_email=recipient_email
                ):
                    blocked_duplicates += 1
                    errors.append(
                        f"job {job_id}: duplicate_send_blocked for {recipient_email}"
                    )
                    continue

                existing = session.execute(
                    select(Application)
                    .where(
                        Application.job_id == job_id,
                        Application.channel == "email",
                        func.lower(Application.recipient_email) == recipient_email.lower(),
                        Application.status.in_(("DRAFT", "APPROVED")),
                    )
                    .order_by(Application.id.desc())
                    .limit(1)
                ).scalar_one_or_none()

                if existing is not None:
                    existing.recipient_email = recipient_email
                    existing.recipient_evidence = recipient_evidence
                    existing.subject = subject
                    existing.body = body
                    existing.resume_id = resume_id
                    if account_id is not None:
                        existing.email_account_id = account_id
                    existing.status = "DRAFT"
                    existing.error_message = None
                    existing.idempotency_key = None
                    row = existing
                else:
                    row = Application(
                        job_id=job_id,
                        channel="email",
                        resume_id=resume_id,
                        email_account_id=account_id,
                        recipient_email=recipient_email,
                        recipient_evidence=recipient_evidence,
                        subject=subject,
                        body=body,
                        status="DRAFT",
                        created_at=_now(),
                    )
                    session.add(row)
                session.flush()
                created_or_updated += 1
                application_ids.append(row.id)

            session.commit()

        return {
            "ok": True,
            "created_or_updated": created_or_updated,
            "blocked_duplicates": blocked_duplicates,
            "errors": errors,
            "application_ids": application_ids,
        }

    def update_draft(
        self,
        application_id: int,
        *,
        recipient_email: str | None = None,
        recipient_evidence: str | None = None,
        subject: str | None = None,
        body: str | None = None,
        resume_id: int | None | object = UNSET,
        email_account_id: int | None | object = UNSET,
    ) -> dict[str, Any]:
        with self.sessions() as session:
            row = session.get(Application, application_id)
            if row is None:
                return {"ok": False, "error": "application_not_found"}
            if row.status not in _EDITABLE_DRAFT_STATUSES:
                return {
                    "ok": False,
                    "error": "invalid_state",
                    "status": row.status,
                    "message": f"cannot edit application in status {row.status}",
                }

            old_recipient = (row.recipient_email or "").strip()
            new_recipient = (
                recipient_email.strip() if recipient_email is not None else old_recipient
            )
            if not is_valid_email(new_recipient):
                return {"ok": False, "error": "invalid_recipient", "message": "invalid recipient_email"}

            if (
                recipient_email is not None
                and new_recipient.lower() != old_recipient.lower()
                and recipient_evidence is None
            ):
                return {
                    "ok": False,
                    "error": "missing_recipient_evidence",
                    "message": "recipient_evidence must be provided when changing recipient_email",
                }

            new_evidence = (
                recipient_evidence.strip()
                if recipient_evidence is not None
                else (row.recipient_evidence or "").strip()
            )
            if not new_evidence:
                return {
                    "ok": False,
                    "error": "missing_recipient_evidence",
                    "message": "recipient_evidence is required",
                }

            new_subject = subject.strip() if subject is not None else (row.subject or "").strip()
            new_body = body.strip() if body is not None else (row.body or "").strip()
            if not new_subject or not new_body:
                return {
                    "ok": False,
                    "error": "missing_content",
                    "message": "subject and body are required",
                }

            target_resume_id: int | None
            if resume_id is UNSET:
                target_resume_id = row.resume_id
            elif resume_id is None:
                target_resume_id = None
            else:
                target_resume_id = int(resume_id)  # type: ignore[arg-type]

            resume_obj: Resume | None = None
            if target_resume_id is not None:
                resume_obj = session.get(Resume, target_resume_id)
                if resume_obj is None:
                    return {"ok": False, "error": "resume_not_found"}
                try:
                    validate_pdf(resume_obj.file_path)
                except AttachmentUnavailable as exc:
                    return {"ok": False, "error": str(exc)}

            target_account_id: int | None
            if email_account_id is UNSET:
                target_account_id = row.email_account_id
            elif email_account_id is None:
                target_account_id = None
            else:
                target_account_id = int(email_account_id)  # type: ignore[arg-type]

            if target_account_id is not None and session.get(EmailAccount, target_account_id) is None:
                return {"ok": False, "error": "email_account_not_found"}

            if self._has_active_or_sent_duplicate(
                session,
                job_id=row.job_id,
                recipient_email=new_recipient,
                exclude_app_id=row.id,
            ):
                return {"ok": False, "error": "duplicate_send_blocked"}

            row.recipient_email = new_recipient
            row.recipient_evidence = new_evidence
            row.subject = new_subject
            row.body = new_body
            row.resume_id = target_resume_id
            row.email_account_id = target_account_id
            row.status = "DRAFT"
            row.error_message = None
            row.idempotency_key = None
            session.commit()

            job = session.get(Job, row.job_id)
            return {
                "ok": True,
                "application": self._app_dict(row, job=job, resume=resume_obj),
            }

    def approve_applications(self, application_ids: Sequence[int]) -> dict[str, Any]:
        approved = 0
        approved_ids: list[int] = []
        blocked: list[dict[str, Any]] = []

        with self.sessions() as session:
            for raw_id in application_ids:
                app_id = int(raw_id)
                row = session.get(Application, app_id)
                if row is None:
                    blocked.append({"application_id": app_id, "reason": "not_found"})
                    continue
                if row.channel != "email":
                    blocked.append({"application_id": app_id, "reason": "not_email_channel"})
                    continue
                if row.status == "UNKNOWN_DELIVERY":
                    blocked.append(
                        {"application_id": app_id, "reason": "unknown_delivery_requires_resolution"}
                    )
                    continue
                if row.status not in {"DRAFT", "FAILED", "APPROVED"}:
                    blocked.append({"application_id": app_id, "reason": f"invalid_state:{row.status}"})
                    continue

                recipient = (row.recipient_email or "").strip()
                if not is_valid_email(recipient):
                    blocked.append({"application_id": app_id, "reason": "invalid_recipient"})
                    continue
                if not (row.recipient_evidence or "").strip():
                    blocked.append({"application_id": app_id, "reason": "missing_recipient_evidence"})
                    continue
                if row.resume_id is not None:
                    resume = session.get(Resume, row.resume_id)
                    if resume is None:
                        blocked.append({"application_id": app_id, "reason": "resume_not_found"})
                        continue
                    try:
                        validate_pdf(resume.file_path)
                    except AttachmentUnavailable as exc:
                        blocked.append({"application_id": app_id, "reason": str(exc)})
                        continue
                if self._has_active_or_sent_duplicate(
                    session,
                    job_id=row.job_id,
                    recipient_email=recipient,
                    exclude_app_id=row.id,
                ):
                    blocked.append({"application_id": app_id, "reason": "duplicate_send_blocked"})
                    continue

                if row.status != "APPROVED":
                    row.status = "APPROVED"
                    row.error_message = None
                approved += 1
                approved_ids.append(row.id)

            session.commit()

        return {
            "ok": True,
            "approved": approved,
            "approved_ids": approved_ids,
            "blocked": blocked,
        }

    def resolve_uncertain(self, application_id: int, action: str) -> dict[str, Any]:
        normalized = (action or "").strip().lower()
        if normalized not in {"mark_sent", "allow_retry"}:
            return {
                "ok": False,
                "error": "invalid_action",
                "message": "action must be 'mark_sent' or 'allow_retry'",
            }

        with self.sessions() as session:
            row = session.get(Application, application_id)
            if row is None:
                return {"ok": False, "error": "application_not_found"}
            if row.status != "UNKNOWN_DELIVERY":
                return {
                    "ok": False,
                    "error": "invalid_state",
                    "message": f"expected UNKNOWN_DELIVERY, got {row.status}",
                }
            job = session.get(Job, row.job_id)
            resume = session.get(Resume, row.resume_id) if row.resume_id else None

            if normalized == "mark_sent":
                row.status = "SENT"
                row.sent_at = row.sent_at or _now()
                row.error_message = None
                if job is not None and STAGE_RANK.get(job.stage, 0) < STAGE_RANK["APPLIED"]:
                    prev = job.stage
                    job.stage = "APPLIED"
                    job.updated_at = _now()
                    session.add(
                        StatusEvent(
                            job_id=job.id,
                            from_stage=prev,
                            to_stage="APPLIED",
                            trigger="user",
                            note=f"resolved_uncertain:mark_sent:app:{row.id}",
                            created_at=_now(),
                        )
                    )
            else:
                row.status = "FAILED"
                row.error_message = "user_allowed_retry"
                row.idempotency_key = None

            session.commit()
            return {"ok": True, "application": self._app_dict(row, job=job, resume=resume)}

    # ---------------- rate-limited batch send ----------------

    def _mark_sent_transition(
        self,
        session: Session,
        app: Application,
        *,
        rfc_message_id: str,
    ) -> None:
        now = _now()
        app.status = "SENT"
        app.message_id = rfc_message_id.strip("<>")[:300]
        app.sent_at = now
        app.error_message = None
        job = session.get(Job, app.job_id)
        if job is not None and STAGE_RANK.get(job.stage, 0) < STAGE_RANK["APPLIED"]:
            prev = job.stage
            job.stage = "APPLIED"
            job.updated_at = now
            session.add(
                StatusEvent(
                    job_id=job.id,
                    from_stage=prev,
                    to_stage="APPLIED",
                    trigger="batch_send",
                    note=f"app:{app.id} to:{app.recipient_email}",
                    created_at=now,
                )
            )

    def send_approved(
        self,
        application_ids: Sequence[int] | None = None,
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
        provider_override: EmailProvider | None = None,
    ) -> dict[str, Any]:
        cfg = self.get_settings()
        daily_limit = int(cfg["daily_send_limit"])
        interval = float(cfg["send_interval_seconds"])

        with self.sessions() as session:
            stmt = (
                select(Application)
                .where(Application.channel == "email", Application.status == "APPROVED")
                .order_by(Application.id.asc())
            )
            if application_ids is not None:
                id_list = [int(x) for x in application_ids]
                if not id_list:
                    return {
                        "ok": True,
                        "sent": 0,
                        "failed": 0,
                        "uncertain": 0,
                        "blocked_duplicate": 0,
                        "skipped_daily_limit": 0,
                        "results": [],
                    }
                stmt = stmt.where(Application.id.in_(id_list))
            pending_ids = [row.id for row in session.execute(stmt).scalars().all()]

        sent_count = 0
        failed_count = 0
        uncertain_count = 0
        blocked_duplicate = 0
        skipped_daily_limit = 0
        actual_send_attempts = 0
        results: list[dict[str, Any]] = []

        for app_id in pending_ids:
            skip_reason: str | None = None
            with _SEND_CLAIM_LOCK, self.sessions() as session:
                if session.bind is not None and session.bind.dialect.name == "sqlite":
                    with contextlib.suppress(Exception):
                        session.execute(text("BEGIN IMMEDIATE"))

                day_start = self._utc_day_start()
                active_or_sent_today = int(
                    session.execute(
                        select(func.count(Application.id)).where(
                            Application.channel == "email",
                            or_(
                                Application.status == "SENDING",
                                and_(
                                    Application.status == "SENT",
                                    Application.sent_at.is_not(None),
                                    Application.sent_at >= day_start,
                                ),
                            ),
                        )
                    ).scalar()
                    or 0
                )
                if active_or_sent_today >= daily_limit:
                    skip_reason = "skipped_daily_limit"
                else:
                    app = session.get(Application, app_id)
                    if app is None or app.status != "APPROVED":
                        skip_reason = "not_approved"
                    else:
                        recipient = (app.recipient_email or "").strip()
                        evidence = (app.recipient_evidence or "").strip()

                        if self._has_active_or_sent_duplicate(
                            session,
                            job_id=app.job_id,
                            recipient_email=recipient,
                            exclude_app_id=app.id,
                        ):
                            skip_reason = "blocked_duplicate"
                        elif not is_valid_email(recipient) or not evidence:
                            app.status = "FAILED"
                            app.error_message = (
                                "invalid_recipient"
                                if not is_valid_email(recipient)
                                else "missing_recipient_evidence"
                            )
                            session.commit()
                            skip_reason = f"failed:{app.error_message}"
                        else:
                            attachment_path: str | None = None
                            attachment_sha = ""
                            if app.resume_id is not None:
                                resume = session.get(Resume, app.resume_id)
                                if resume is None:
                                    app.status = "FAILED"
                                    app.error_message = "resume_not_found"
                                    session.commit()
                                    skip_reason = "failed:resume_not_found"
                                else:
                                    try:
                                        attachment_sha = validate_pdf(resume.file_path)
                                        attachment_path = resume.file_path
                                    except AttachmentUnavailable as exc:
                                        app.status = "FAILED"
                                        app.error_message = str(exc)
                                        session.commit()
                                        skip_reason = f"failed:{exc}"

                            if skip_reason is None:
                                acct = self._resolve_sender_account(session, app.email_account_id)
                                if provider_override is None and acct is None:
                                    app.status = "FAILED"
                                    app.error_message = "no_email_account"
                                    session.commit()
                                    skip_reason = "failed:no_email_account"
                                else:
                                    resolved_acct_id = acct.id if acct is not None else None
                                    sender_addr = (
                                        acct.address
                                        if acct is not None
                                        else "applicant@offerbomber.local"
                                    )
                                    payload_hash = sha256_of(
                                        recipient.lower(),
                                        app.subject or "",
                                        app.body or "",
                                        attachment_sha,
                                    )
                                    idem_key = f"app:{app.id}:{payload_hash[:16]}"

                                    prior_idem = session.execute(
                                        select(Application).where(
                                            Application.idempotency_key == idem_key,
                                            Application.status.in_(("SENT", "UNKNOWN_DELIVERY")),
                                        )
                                    ).scalar_one_or_none()
                                    if prior_idem is not None:
                                        skip_reason = f"replay:{prior_idem.status}"
                                    else:
                                        try:
                                            claim = session.execute(
                                                update(Application)
                                                .where(
                                                    Application.id == app.id,
                                                    Application.status == "APPROVED",
                                                )
                                                .values(
                                                    status="SENDING",
                                                    idempotency_key=idem_key,
                                                    email_account_id=resolved_acct_id,
                                                )
                                            )
                                            session.commit()
                                            if claim.rowcount != 1:
                                                skip_reason = "already_in_flight"
                                            else:
                                                subject_text = app.subject or ""
                                                body_text = app.body or ""
                                        except IntegrityError:
                                            session.rollback()
                                            skip_reason = "blocked_duplicate"

            if skip_reason is not None:
                if skip_reason == "skipped_daily_limit":
                    skipped_daily_limit += 1
                    results.append({"application_id": app_id, "status": "skipped_daily_limit"})
                elif skip_reason == "blocked_duplicate":
                    blocked_duplicate += 1
                    results.append(
                        {
                            "application_id": app_id,
                            "status": "blocked_duplicate",
                            "error": "duplicate_send_blocked",
                        }
                    )
                elif skip_reason == "already_in_flight":
                    results.append({"application_id": app_id, "status": "already_in_flight"})
                elif skip_reason.startswith("replay:"):
                    results.append(
                        {
                            "application_id": app_id,
                            "status": skip_reason.split(":", 1)[1],
                            "idempotent_replay": True,
                        }
                    )
                elif skip_reason.startswith("failed:"):
                    err_msg = skip_reason.split(":", 1)[1]
                    failed_count += 1
                    results.append(
                        {"application_id": app_id, "status": "FAILED", "error": err_msg}
                    )
                continue

            # Apply rate limit between consecutive actual SMTP attempts.
            if actual_send_attempts > 0 and interval > 0:
                delay = max(0.0, interval * random.uniform(0.85, 1.15))
                sleep_fn(delay)
            actual_send_attempts += 1

            sender_domain = sender_addr.split("@")[-1] if "@" in sender_addr else "offerbomber.local"
            rfc_msg_id = make_msgid(domain=sender_domain)

            active_provider: EmailProvider | None = provider_override
            provider_err: str | None = None
            if active_provider is None:
                try:
                    active_provider = self.email_service.provider(resolved_acct_id)
                except Exception as exc:  # noqa: BLE001
                    provider_err = str(exc)

            if active_provider is None:
                with self.sessions() as session:
                    row = session.get(Application, app_id)
                    if row is not None:
                        row.status = "FAILED"
                        row.error_message = provider_err or "provider_unavailable"
                        session.commit()
                failed_count += 1
                results.append(
                    {
                        "application_id": app_id,
                        "status": "FAILED",
                        "error": provider_err or "provider_unavailable",
                    }
                )
                continue

            prepared = PreparedMessage(
                to=recipient,
                subject=subject_text,
                body=body_text,
                attachment_path=attachment_path,
                rfc_message_id=rfc_msg_id,
                from_address=sender_addr,
            )

            try:
                sent_msg = active_provider.send(prepared, idem_key)
            except DeliveryUncertain:
                verified_dto = None
                try:
                    verified_dto = active_provider.find_sent_message(rfc_message_id=rfc_msg_id)
                except ProviderUnavailable:
                    verified_dto = None

                with self.sessions() as session:
                    row = session.get(Application, app_id)
                    if row is not None:
                        if verified_dto is not None:
                            confirmed_id = verified_dto.rfc_message_id or rfc_msg_id
                            self._mark_sent_transition(
                                session, row, rfc_message_id=confirmed_id
                            )
                            session.commit()
                            sent_count += 1
                            results.append(
                                {
                                    "application_id": app_id,
                                    "status": "SENT",
                                    "message_id": row.message_id,
                                    "verified_after_uncertain": True,
                                }
                            )
                        else:
                            row.status = "UNKNOWN_DELIVERY"
                            row.error_message = "delivery_uncertain"
                            session.commit()
                            uncertain_count += 1
                            results.append(
                                {
                                    "application_id": app_id,
                                    "status": "UNKNOWN_DELIVERY",
                                    "error": "delivery_uncertain",
                                }
                            )
                continue
            except (ProviderUnavailable, RecipientNotVerified, AttachmentUnavailable) as exc:
                with self.sessions() as session:
                    row = session.get(Application, app_id)
                    if row is not None:
                        row.status = "FAILED"
                        row.error_message = str(exc)
                        session.commit()
                failed_count += 1
                results.append(
                    {"application_id": app_id, "status": "FAILED", "error": str(exc)}
                )
                continue
            except Exception as exc:  # noqa: BLE001
                err_text = f"{type(exc).__name__}: {exc}"
                with self.sessions() as session:
                    row = session.get(Application, app_id)
                    if row is not None:
                        row.status = "FAILED"
                        row.error_message = err_text
                        session.commit()
                failed_count += 1
                results.append(
                    {"application_id": app_id, "status": "FAILED", "error": err_text}
                )
                continue

            final_rfc_id = sent_msg.rfc_message_id or rfc_msg_id
            with self.sessions() as session:
                row = session.get(Application, app_id)
                if row is not None:
                    self._mark_sent_transition(session, row, rfc_message_id=final_rfc_id)
                    session.commit()
                    msg_id_clean = row.message_id or ""
                else:
                    msg_id_clean = final_rfc_id.strip("<>")
            sent_count += 1
            results.append(
                {
                    "application_id": app_id,
                    "status": "SENT",
                    "message_id": msg_id_clean,
                }
            )

        return {
            "ok": True,
            "sent": sent_count,
            "failed": failed_count,
            "uncertain": uncertain_count,
            "blocked_duplicate": blocked_duplicate,
            "skipped_daily_limit": skipped_daily_limit,
            "results": results,
        }

    # ---------------- portal manual tracking & queries ----------------

    def mark_portal_applied(
        self,
        job_id: int,
        *,
        resume_id: int | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        with self.sessions() as session:
            job = session.get(Job, job_id)
            if job is None:
                return {"ok": False, "error": "job_not_found", "message": f"job {job_id} not found"}

            target_resume_id = resume_id if resume_id is not None else self._default_resume_id(session, job)
            resume_obj: Resume | None = None
            if target_resume_id is not None:
                resume_obj = session.get(Resume, int(target_resume_id))
                if resume_obj is None:
                    return {
                        "ok": False,
                        "error": "resume_not_found",
                        "message": f"resume {target_resume_id} not found",
                    }

            now = _now()
            existing = session.execute(
                select(Application)
                .where(
                    Application.job_id == job_id,
                    Application.channel == "portal",
                    Application.status == "APPLIED_MANUAL",
                )
                .order_by(Application.id.desc())
                .limit(1)
            ).scalar_one_or_none()

            if existing is not None:
                existing.resume_id = target_resume_id
                existing.sent_at = existing.sent_at or now
                app = existing
            else:
                app = Application(
                    job_id=job_id,
                    channel="portal",
                    resume_id=target_resume_id,
                    status="APPLIED_MANUAL",
                    sent_at=now,
                    created_at=now,
                )
                session.add(app)
                session.flush()

            if STAGE_RANK.get(job.stage, 0) < STAGE_RANK["APPLIED"]:
                prev = job.stage
                job.stage = "APPLIED"
                job.updated_at = now
                session.add(
                    StatusEvent(
                        job_id=job.id,
                        from_stage=prev,
                        to_stage="APPLIED",
                        trigger="user",
                        note=note or "portal_applied",
                        created_at=now,
                    )
                )

            session.commit()
            return {
                "ok": True,
                "application": self._app_dict(app, job=job, resume=resume_obj),
                "job_stage": job.stage,
            }

    def list_applications(
        self,
        *,
        status: str = "",
        channel: str = "",
        job_id: int | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        with self.sessions() as session:
            stmt = select(Application)
            if status and status.strip():
                stmt = stmt.where(Application.status == status.strip().upper())
            if channel and channel.strip():
                stmt = stmt.where(Application.channel == channel.strip().lower())
            if job_id is not None:
                stmt = stmt.where(Application.job_id == int(job_id))

            rows = (
                session.execute(
                    stmt.order_by(Application.id.desc()).limit(max(1, min(int(limit), 500)))
                )
                .scalars()
                .all()
            )
            if not rows:
                return []

            job_ids = {r.job_id for r in rows}
            resume_ids = {r.resume_id for r in rows if r.resume_id is not None}
            jobs_by_id = {
                j.id: j
                for j in session.execute(select(Job).where(Job.id.in_(job_ids))).scalars().all()
            }
            resumes_by_id = (
                {
                    r.id: r
                    for r in session.execute(
                        select(Resume).where(Resume.id.in_(resume_ids))
                    ).scalars().all()
                }
                if resume_ids
                else {}
            )
            return [
                self._app_dict(
                    row,
                    job=jobs_by_id.get(row.job_id),
                    resume=resumes_by_id.get(row.resume_id) if row.resume_id else None,
                )
                for row in rows
            ]

    def get_dashboard_summary(self) -> dict[str, Any]:
        cfg = self.get_settings()
        daily_limit = int(cfg["daily_send_limit"])
        interval = float(cfg["send_interval_seconds"])

        with self.sessions() as session:
            stage_rows = session.execute(
                select(Job.stage, func.count(Job.id)).group_by(Job.stage)
            ).all()
            stage_counts = {stage: 0 for stage in STAGES}
            for stage, cnt in stage_rows:
                stage_counts[str(stage)] = int(cnt)

            channel_rows = session.execute(
                select(Job.channel, func.count(Job.id)).group_by(Job.channel)
            ).all()
            channel_counts = {"email": 0, "portal": 0, "both": 0}
            for ch, cnt in channel_rows:
                channel_counts[str(ch)] = int(cnt)

            sent_today = self._sent_today_count(session)
            pending_drafts = int(
                session.execute(
                    select(func.count(Application.id)).where(
                        Application.channel == "email",
                        Application.status.in_(("DRAFT", "APPROVED")),
                    )
                ).scalar()
                or 0
            )
            pending_portal = int(
                session.execute(
                    select(func.count(Job.id)).where(
                        Job.stage == "SHORTLISTED",
                        Job.channel.in_(("portal", "both")),
                    )
                ).scalar()
                or 0
            )
            pending_email_reviews = int(
                session.execute(
                    select(func.count(EmailMessage.id)).where(
                        EmailMessage.needs_human_review.is_(True),
                        EmailMessage.review_status == "PENDING",
                    )
                ).scalar()
                or 0
            )
            email_configured = (
                session.execute(select(EmailAccount.id).limit(1)).scalar_one_or_none()
                is not None
            )

        return {
            "ok": True,
            "stages": stage_counts,
            "channels": channel_counts,
            "daily_send": {
                "sent_today": sent_today,
                "daily_limit": daily_limit,
                "remaining": max(0, daily_limit - sent_today),
                "send_interval_seconds": interval,
            },
            "pending_drafts": pending_drafts,
            "pending_portal": pending_portal,
            "pending_email_reviews": pending_email_reviews,
            "email_configured": email_configured,
        }
