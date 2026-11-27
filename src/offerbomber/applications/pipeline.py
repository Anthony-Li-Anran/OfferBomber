"""Application pipeline with provider-agnostic delivery and durable idempotency.

State machine:
DISCOVERED -> MATCHED -> PREPARING -> READY -> PENDING_APPROVAL ->
SUBMITTING -> SUBMITTED -> ACKNOWLEDGED -> ASSESSMENT/INTERVIEW/OFFER/REJECTED
PENDING_APPROVAL -> MANUAL_ACTION_REQUIRED when no real external submission exists.
MANUAL_ACTION_REQUIRED -> SUBMITTED only with explicit user confirmation evidence.

Safety:
- Drafts require a human-approved, single-use token.
- SMTP uncertain delivery is never retried blindly; it is verified or reviewed.
- Attachments are SHA-256 bound to the approved payload.
- AUTO mode requires an explicit, revocable grant with scope and limits.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from email.utils import make_msgid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from ..integrations.mcp.confirmations import ConfirmationStore
from ..storage.models import (
    Application, ApplicationDraft, ApplicationEvent, AutomationGrant,
    AutomationState, EmailAccount, EmailMessage, EmailSendRecord, Job, ResumeVersion,
    SearchProfile,
)
from .email_provider import (
    AttachmentUnavailable, DeliveryUncertain, EmailProvider, PreparedMessage,
    ProviderUnavailable, RecipientNotVerified, is_valid_email, sha256_file,
    validate_pdf,
)

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "DISCOVERED": {"MATCHED", "PREPARING", "CLOSED"},
    "MATCHED": {"PREPARING", "CLOSED"},
    "PREPARING": {"READY", "FAILED"},
    "READY": {"PENDING_APPROVAL", "FAILED", "CLOSED"},
    "PENDING_APPROVAL": {"SUBMITTING", "MANUAL_ACTION_REQUIRED", "REJECTED", "CLOSED"},
    "SUBMITTING": {"SUBMITTED", "FAILED", "UNKNOWN_DELIVERY", "MANUAL_ACTION_REQUIRED"},
    "UNKNOWN_DELIVERY": {"SUBMITTED", "NEEDS_REVIEW", "FAILED"},
    "NEEDS_REVIEW": {"SUBMITTED", "FAILED", "CLOSED"},
    "MANUAL_ACTION_REQUIRED": {"SUBMITTED", "FAILED", "CLOSED"},
    "SUBMITTED": {"ACKNOWLEDGED", "FAILED"},
    "ACKNOWLEDGED": {"ASSESSMENT", "INTERVIEW", "OFFER", "REJECTED", "FAILED"},
    "ASSESSMENT": {"INTERVIEW", "OFFER", "REJECTED", "CLOSED"},
    "INTERVIEW": {"OFFER", "REJECTED", "CLOSED"},
    "OFFER": {"CLOSED"},
    "REJECTED": {"CLOSED"},
    "FAILED": {"PREPARING", "CLOSED"},
    "CLOSED": set(),
}

CHANNEL_EMAIL = "EMAIL"
CHANNEL_FORM = "OFFICIAL_FORM"
CHANNEL_ATS = "ATS"
CHANNEL_EXTERNAL = "EXTERNAL_PLATFORM"
CHANNEL_MANUAL = "MANUAL"
CHANNEL_UNKNOWN = "UNKNOWN"
MANUAL_CHANNELS = {CHANNEL_FORM, CHANNEL_ATS, CHANNEL_EXTERNAL, CHANNEL_MANUAL}


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _canonical(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class ApplicationPipeline:
    def __init__(
        self,
        sessions: sessionmaker,
        confirmations: ConfirmationStore,
        *,
        user_id: str = "default",
        email_service: Any | None = None,
    ) -> None:
        self.sessions = sessions
        self.confirmations = confirmations
        self.user_id = user_id
        self.email_service = email_service

    # ---------------- state helpers ----------------

    def _get_app(self, session, application_id: int) -> Application | None:
        row = session.get(Application, application_id)
        if row is None or row.user_id != self.user_id:
            return None
        return row

    def _transition(self, session, app: Application, target: str, *, detail: str = "") -> bool:
        if target not in ALLOWED_TRANSITIONS.get(app.status, set()):
            return False
        previous = app.status
        app.status = target
        app.updated_at = _now()
        session.add(ApplicationEvent(
            user_id=self.user_id,
            application_id=app.id,
            event_type=f"{previous}->{target}",
            payload=_canonical({"detail": detail, "at": _now().isoformat()}),
            created_at=_now(),
            updated_at=_now(),
        ))
        return True

    def ensure_application(self, job_id: int, *, channel: str = CHANNEL_UNKNOWN) -> tuple[int, bool]:
        """Idempotent per (user, job): returns (application_id, created)."""
        with self.sessions() as session:
            if session.get(Job, job_id) is None:
                raise ValueError(f"job {job_id} not found")
            row = session.execute(
                select(Application).where(
                    Application.user_id == self.user_id, Application.job_id == job_id
                )
            ).scalar_one_or_none()
            if row is not None:
                anchor = session.execute(
                    select(ApplicationDraft).where(
                        ApplicationDraft.user_id == self.user_id,
                        ApplicationDraft.application_id == row.id,
                        ApplicationDraft.status == "ANCHOR",
                    ).limit(1)
                ).scalar_one_or_none()
                if anchor is None:
                    session.add(ApplicationDraft(
                        user_id=self.user_id, application_id=row.id, channel=channel,
                        status="ANCHOR", created_at=_now(), updated_at=_now(),
                    ))
                    session.commit()
                return row.id, False
            row = Application(
                user_id=self.user_id, job_id=job_id, status="DISCOVERED",
                channel=channel, created_at=_now(), updated_at=_now(),
            )
            session.add(row)
            session.flush()
            session.add(ApplicationDraft(
                user_id=self.user_id, application_id=row.id, channel=channel,
                status="ANCHOR", created_at=_now(), updated_at=_now(),
            ))
            session.commit()
            return row.id, True

    # ---------------- prepare ----------------

    def prepare(
        self,
        application_id: int,
        *,
        channel: str,
        recipient: str,
        subject: str,
        body: str,
        resume_version_id: int | None = None,
        attachment_path: str | None = None,
        account_id: int | None = None,
    ) -> dict[str, Any]:
        """Create an immutable draft + approval token. No external side effects."""
        if channel == CHANNEL_EMAIL and not is_valid_email(recipient):
            return {"ok": False, "error": "invalid_recipient"}
        attachment_sha = ""
        if attachment_path:
            try:
                attachment_sha = validate_pdf(attachment_path)
            except AttachmentUnavailable as exc:
                return {"ok": False, "error": str(exc)}
            if channel == CHANNEL_EMAIL and account_id is None and self.email_service is not None:
                try:
                    account_id = self.email_service._account_row().id
                except Exception:
                    account_id = None

        payload = {
            "application_id": application_id,
            "user_id": self.user_id,
            "channel": channel,
            "recipient": recipient,
            "subject": subject,
            "body": body,
            "resume_version_id": resume_version_id,
            "attachment_path": attachment_path,
            "attachment_sha256": attachment_sha,
            "account_id": account_id,
        }
        payload_hash = _sha256(_canonical(payload))

        with self.sessions() as session:
            app = self._get_app(session, application_id)
            if app is None:
                return {"ok": False, "error": "application_not_found"}
            if app.status not in {"DISCOVERED", "MATCHED", "PREPARING", "READY", "FAILED"}:
                return {"ok": False, "error": "invalid_state", "status": app.status}
            if resume_version_id is not None:
                version = session.get(ResumeVersion, resume_version_id)
                if version is None or getattr(version, "user_id", None) != self.user_id:
                    return {"ok": False, "error": "unauthorized_resume_version"}
            if app.status in {"DISCOVERED", "MATCHED", "FAILED"}:
                self._transition(session, app, "PREPARING", detail="preparing application")
            self._transition(session, app, "READY", detail="draft ready for approval")
            app.channel = channel
            app.recipient = recipient if channel == CHANNEL_EMAIL else None
            app.account_id = account_id

            existing = session.execute(
                select(ApplicationDraft).where(
                    ApplicationDraft.user_id == self.user_id,
                    ApplicationDraft.application_id == application_id,
                    ApplicationDraft.status == "READY",
                ).limit(1)
            ).scalar_one_or_none()
            if existing:
                session.delete(existing)
            draft = ApplicationDraft(
                application_id=application_id, user_id=self.user_id, account_id=account_id,
                channel=channel, recipient=recipient, subject=subject, body=body,
                resume_version_id=resume_version_id, attachment_path=attachment_path,
                attachment_sha256=attachment_sha or None, payload_hash=payload_hash,
                status="READY", created_at=_now(), updated_at=_now(),
            )
            session.add(draft)
            session.commit()
            session.refresh(draft)
            draft_id = draft.id

        token = self.confirmations.create(
            {"action": "submit_application", "preview": payload, "draft_id": draft_id},
            user_id=self.user_id, action="submit_application", job_id=application_id,
            plan_sha256=payload_hash, plan_snapshot=payload,
        )
        with self.sessions() as session:
            draft = session.get(ApplicationDraft, draft_id)
            draft.confirmation_token = token
            draft.status = "PENDING_APPROVAL"
            app = self._get_app(session, application_id)
            self._transition(session, app, "PENDING_APPROVAL", detail="awaiting human approval")
            session.commit()
        return {
            "ok": True, "application_id": application_id, "draft_id": draft_id,
            "confirmation_token": token, "payload_sha256": payload_hash,
            "preview": {
                "channel": channel, "recipient": recipient, "subject": subject,
                "body_preview": body[:400], "resume_version_id": resume_version_id,
                "attachment": attachment_path, "attachment_sha256": attachment_sha,
            },
            "approval": "A human must run offerbomber mcp approve <token> in a local terminal.",
        }

    # ---------------- submit ----------------

    def _send_record(self, session, idempotency_key: str) -> EmailSendRecord | None:
        return session.execute(
            select(EmailSendRecord).where(
                EmailSendRecord.user_id == self.user_id,
                EmailSendRecord.idempotency_key == idempotency_key,
            )
        ).scalar_one_or_none()

    def _assert_attachment(self, snapshot: dict[str, Any]) -> str:
        path = snapshot.get("attachment_path")
        if not path:
            return ""
        digest = validate_pdf(path)
        approved = snapshot.get("attachment_sha256") or ""
        if approved and digest != approved:
            raise AttachmentUnavailable("attachment changed after approval")
        snapshot["attachment_sha256"] = digest
        return digest

    def submit(
        self,
        confirmation_token: str,
        provider: EmailProvider | None = None,
        *,
        allow_write: bool = False,
    ) -> dict[str, Any]:
        record = self.confirmations.get_record(confirmation_token, user_id=self.user_id)
        if record is None or record.get("status") != "APPROVED":
            return {"ok": False, "error": "not_approved"}
        if not allow_write:
            return {"ok": False, "error": "write_not_allowed"}
        payload = self.confirmations.consume(
            confirmation_token, user_id=self.user_id, require_approved=True
        )
        if payload is None:
            return {"ok": False, "error": "confirmation_expired"}
        snapshot = dict(payload.get("preview", payload))
        if _sha256(_canonical(snapshot)) != record.get("plan_sha256"):
            return {"ok": False, "error": "plan_tampered"}

        application_id = int(snapshot["application_id"])
        channel = snapshot["channel"]
        idempotency_key = f"app:{application_id}:{record.get('plan_sha256')}"

        with self.sessions() as session:
            app = self._get_app(session, application_id)
            if app is None:
                return {"ok": False, "error": "application_not_found"}
            existing = self._send_record(session, idempotency_key)
            if existing is not None and existing.send_status in {"SENT", "UNKNOWN_DELIVERY", "NEEDS_REVIEW"}:
                return {
                    "ok": True, "application_id": application_id,
                    "status": existing.send_status, "channel": channel,
                    "external_id": existing.rfc_message_id or "",
                    "idempotent_replay": True,
                }
            if app.status != "PENDING_APPROVAL":
                return {"ok": False, "error": "invalid_state"}
            if not self._auto_allowed(
                session, channel, application_id, snapshot.get("account_id")
            ):
                return {"ok": False, "error": "automation_paused"}
            self._transition(session, app, "SUBMITTING", detail="submitting approved draft")
            session.commit()

        if channel in MANUAL_CHANNELS:
            with self.sessions() as session:
                app = self._get_app(session, application_id)
                self._transition(
                    session, app, "MANUAL_ACTION_REQUIRED",
                    detail="no verified external submission; user must confirm manually",
                )
                draft = session.execute(
                    select(ApplicationDraft).where(
                        ApplicationDraft.user_id == self.user_id,
                        ApplicationDraft.confirmation_token == confirmation_token,
                    ).limit(1)
                ).scalar_one_or_none()
                if draft:
                    draft.status = "MANUAL_ACTION_REQUIRED"
                session.commit()
            return {
                "ok": True, "application_id": application_id,
                "status": "MANUAL_ACTION_REQUIRED", "channel": channel,
                "external_id": "", "manual_action_required": True,
            }

        if channel != CHANNEL_EMAIL:
            with self.sessions() as session:
                app = self._get_app(session, application_id)
                if app:
                    self._transition(session, app, "FAILED", detail="unsupported channel")
                    session.commit()
            return {"ok": False, "error": "unsupported_channel"}

        try:
            attachment_sha = self._assert_attachment(snapshot)
        except AttachmentUnavailable as exc:
            with self.sessions() as session:
                app = self._get_app(session, application_id)
                if app and app.status == "SUBMITTING":
                    self._transition(session, app, "FAILED", detail=str(exc))
                    session.commit()
            return {"ok": False, "error": str(exc)}

        rfc_message_id = make_msgid(domain="offerbomber.local")
        with self.sessions() as session:
            send_row = self._send_record(session, idempotency_key)
            if send_row is None:
                send_row = EmailSendRecord(
                    user_id=self.user_id,
                    account_id=snapshot.get("account_id"),
                    application_id=application_id,
                    recipient=snapshot["recipient"], subject=snapshot["subject"],
                    approved_payload_hash=record["plan_sha256"],
                    attachment_sha256=attachment_sha or None,
                    rfc_message_id=rfc_message_id, idempotency_key=idempotency_key,
                    send_status="APPROVED", attempt_count=0,
                    created_at=_now(), updated_at=_now(),
                )
                session.add(send_row)
            send_row.send_status = "SENDING"
            send_row.attempt_count += 1
            send_row.updated_at = _now()
            session.commit()

        active_provider = provider
        if active_provider is None and self.email_service is not None:
            try:
                active_provider = self.email_service.provider(snapshot.get("account_id"))
            except ProviderUnavailable as exc:
                active_provider = None

        try:
            if active_provider is None or not active_provider.is_authorized():
                raise ProviderUnavailable("no authorized email provider")
            message = PreparedMessage(
                to=snapshot["recipient"], subject=snapshot["subject"], body=snapshot["body"],
                attachment_path=snapshot.get("attachment_path"),
                rfc_message_id=rfc_message_id,
                from_address=(
                    self.email_service._account_row(snapshot.get("account_id")).email
                    if self.email_service is not None and self.email_service._account_row(snapshot.get("account_id"))
                    else None
                ),
            )
            sent = active_provider.send(message, idempotency_key)
        except DeliveryUncertain as exc:
            return self._handle_uncertain(
                application_id, idempotency_key, record["plan_sha256"], active_provider, str(exc),
                rfc_message_id=rfc_message_id,
            )
        except (ProviderUnavailable, RecipientNotVerified, AttachmentUnavailable) as exc:
            with self.sessions() as session:
                app = self._get_app(session, application_id)
                if app and app.status == "SUBMITTING":
                    self._transition(session, app, "FAILED", detail=type(exc).__name__)
                row = self._send_record(session, idempotency_key)
                if row:
                    row.send_status = "FAILED"
                    row.last_error = type(exc).__name__
                    row.updated_at = _now()
                session.commit()
            return {"ok": False, "error": "submit_failed", "message": type(exc).__name__}

        with self.sessions() as session:
            app = self._get_app(session, application_id)
            self._transition(session, app, "SUBMITTED", detail="delivery accepted by provider")
            app.idempotency_key = idempotency_key
            draft = session.execute(
                select(ApplicationDraft).where(
                    ApplicationDraft.user_id == self.user_id,
                    ApplicationDraft.confirmation_token == confirmation_token,
                ).limit(1)
            ).scalar_one_or_none()
            if draft:
                draft.status = "SUBMITTED"
            row = self._send_record(session, idempotency_key)
            if row:
                row.send_status = "SENT"
                row.rfc_message_id = getattr(sent, "rfc_message_id", "") or rfc_message_id
                row.verified_at = _now()
                row.updated_at = _now()
            if self.email_service is not None and snapshot.get("account_id"):
                session.add(EmailMessage(
                    user_id=self.user_id, account_id=snapshot["account_id"],
                    provider=getattr(active_provider, "name", "unknown"),
                    provider_message_id=sent.provider_message_id or rfc_message_id,
                    rfc_message_id=getattr(sent, "rfc_message_id", "") or rfc_message_id,
                    direction="outbound", from_addr=message.from_address or "",
                    to_addr=message.to, subject=message.subject,
                    body_preview=message.body[:1000], application_id=application_id,
                    sent_at=_now(), created_at=_now(), updated_at=_now(),
                ))
            self._increment_daily(session)
            session.commit()
        return {
            "ok": True, "application_id": application_id, "status": "SUBMITTED",
            "channel": channel, "external_id": sent.provider_message_id or rfc_message_id,
            "rfc_message_id": getattr(sent, "rfc_message_id", "") or rfc_message_id,
            "manual_action_required": False,
        }

    def _handle_uncertain(
        self, application_id: int, idempotency_key: str, payload_hash: str,
        provider: EmailProvider | None, detail: str, *, rfc_message_id: str = "",
    ) -> dict[str, Any]:
        verified = False
        if provider is not None:
            try:
                verified = provider.find_sent_message(rfc_message_id=rfc_message_id) is not None
            except ProviderUnavailable:
                verified = False
        status = "SUBMITTED" if verified else "UNKNOWN_DELIVERY"
        with self.sessions() as session:
            app = self._get_app(session, application_id)
            if app and app.status == "SUBMITTING":
                self._transition(session, app, status, detail="smtp delivery verification")
            row = self._send_record(session, idempotency_key)
            if row:
                row.send_status = status
                row.last_error = detail[:500]
                row.verified_at = _now() if verified else None
                row.updated_at = _now()
            if verified:
                self._increment_daily(session)
            session.commit()
        return {
            "ok": verified, "application_id": application_id, "status": status,
            "error": None if verified else "delivery_uncertain",
            "manual_action_required": not verified,
        }

    def confirm_manual_submission(
        self, application_id: int, *, evidence: str, allow_write: bool = False
    ) -> dict[str, Any]:
        """Human-only transition after a real external manual submission."""
        if not allow_write or len(evidence.strip()) < 4:
            return {"ok": False, "error": "invalid_confirmation"}
        with self.sessions() as session:
            app = self._get_app(session, application_id)
            if app is None or app.status != "MANUAL_ACTION_REQUIRED":
                return {"ok": False, "error": "invalid_state"}
            self._transition(session, app, "SUBMITTED", detail=f"manual evidence: {evidence[:200]}")
            session.commit()
        return {"ok": True, "application_id": application_id, "status": "SUBMITTED"}

    # ---------------- automation control ----------------

    @staticmethod
    def _normalized_company(session, application_id: int | None) -> str:
        if application_id is None:
            return ""
        app = session.get(Application, application_id)
        if app is None:
            return ""
        job = session.get(Job, app.job_id)
        if job is None:
            return ""
        return (job.normalized_company or job.company or "").strip().lower()

    def _company_send_count(self, session, company: str, application_id: int | None) -> int:
        rows = session.execute(
            select(EmailSendRecord.application_id).where(
                EmailSendRecord.user_id == self.user_id,
                EmailSendRecord.created_at >= _now() - timedelta(days=7),
                EmailSendRecord.send_status.in_({
                    "SENT", "UNKNOWN_DELIVERY", "NEEDS_REVIEW",
                }),
                EmailSendRecord.application_id.is_not(None),
            )
        ).scalars().all()
        return sum(
            1 for other_id in rows
            if other_id != application_id
            and self._normalized_company(session, other_id) == company
        )

    def _auto_allowed(
        self, session, channel: str, application_id: int | None = None,
        account_id: int | None = None,
    ) -> bool:
        state = session.execute(
            select(AutomationState).where(AutomationState.user_id == self.user_id)
        ).scalar_one_or_none()
        if state is None or state.paused or state.mode == "MANUAL":
            return False
        today = datetime.now().strftime("%Y-%m-%d")
        if state.counter_date != today:
            state.sent_today = 0
            state.counter_date = today
        if state.sent_today >= state.max_per_day:
            return False
        if state.mode == "ASSISTED":
            return True
        now = _now()
        weekly_count = int(session.execute(
            select(func.count(EmailSendRecord.id)).where(
                EmailSendRecord.user_id == self.user_id,
                EmailSendRecord.created_at >= now - timedelta(days=7),
                EmailSendRecord.send_status.in_({
                    "SENT", "UNKNOWN_DELIVERY", "NEEDS_REVIEW",
                }),
            )
        ).scalar_one() or 0)
        company = self._normalized_company(session, application_id)
        stmt = select(AutomationGrant).where(
            AutomationGrant.user_id == self.user_id,
            AutomationGrant.revoked_at.is_(None),
            AutomationGrant.channel == channel,
        )
        if account_id is not None:
            stmt = stmt.where(AutomationGrant.account_id == account_id)
        grants = session.execute(stmt).scalars().all()
        for grant in grants:
            if grant.expires_at and grant.expires_at <= now:
                continue
            if grant.daily_limit and state.sent_today >= grant.daily_limit:
                continue
            if grant.weekly_limit and weekly_count >= grant.weekly_limit:
                continue
            if (
                grant.max_per_company > 0 and company
                and self._company_send_count(session, company, application_id) >= grant.max_per_company
            ):
                continue
            return True
        return False

    def _increment_daily(self, session) -> None:
        state = session.execute(
            select(AutomationState).where(AutomationState.user_id == self.user_id)
        ).scalar_one_or_none()
        if state is None:
            return
        today = datetime.now().strftime("%Y-%m-%d")
        if state.counter_date != today:
            state.sent_today = 0
            state.counter_date = today
        state.sent_today += 1
        state.updated_at = _now()

    def set_mode(self, mode: str, *, max_per_day: int = 0, paused: bool | None = None) -> dict[str, Any]:
        if mode not in {"MANUAL", "ASSISTED", "AUTO"}:
            return {"ok": False, "error": "invalid_mode"}
        if mode == "AUTO" and max_per_day <= 0:
            return {"ok": False, "error": "auto_requires_daily_cap"}
        with self.sessions() as session:
            state = session.execute(
                select(AutomationState).where(AutomationState.user_id == self.user_id)
            ).scalar_one_or_none()
            if state is None:
                state = AutomationState(
                    user_id=self.user_id, mode=mode, max_per_day=max_per_day,
                    paused=(mode == "MANUAL") if paused is None else paused,
                    created_at=_now(), updated_at=_now(),
                )
                session.add(state)
            else:
                state.mode = mode
                state.max_per_day = max_per_day
                state.paused = (mode == "MANUAL") if paused is None else paused
                state.updated_at = _now()
            session.commit()
        return {"ok": True, "mode": mode, "max_per_day": max_per_day, "paused": state.paused}

    def pause(self, paused: bool = True) -> dict[str, Any]:
        with self.sessions() as session:
            state = session.execute(
                select(AutomationState).where(AutomationState.user_id == self.user_id)
            ).scalar_one_or_none()
            if state is None:
                state = AutomationState(
                    user_id=self.user_id, paused=paused, created_at=_now(), updated_at=_now()
                )
                session.add(state)
            else:
                state.paused = paused
                state.updated_at = _now()
            session.commit()
        return {"ok": True, "paused": state.paused}

    def grant_auto(
        self,
        account_id: int,
        channel: str,
        *,
        profile_id: int | None = None,
        scope: dict[str, Any] | None = None,
        daily_limit: int = 0,
        weekly_limit: int = 0,
        max_per_company: int = 1,
        expires_at: datetime | None = None,
        allow_write: bool = False,
    ) -> dict[str, Any]:
        """Create an explicit AUTO grant. Never called by the model itself."""
        if not allow_write:
            return {"ok": False, "error": "write_not_allowed"}
        if channel not in {
            CHANNEL_EMAIL, CHANNEL_FORM, CHANNEL_ATS, CHANNEL_EXTERNAL, CHANNEL_MANUAL,
        }:
            return {"ok": False, "error": "invalid_channel"}
        if daily_limit <= 0 or expires_at is None or expires_at <= _now():
            return {"ok": False, "error": "invalid_grant"}
        if weekly_limit < 0 or max_per_company < 0:
            return {"ok": False, "error": "invalid_grant"}
        if scope is not None and not isinstance(scope, dict):
            return {"ok": False, "error": "invalid_scope"}
        with self.sessions() as session:
            account = session.get(EmailAccount, account_id)
            if account is None or account.user_id != self.user_id:
                return {"ok": False, "error": "account_not_found"}
            if profile_id is not None:
                profile = session.get(SearchProfile, profile_id)
                if profile is None or profile.user_id != self.user_id:
                    return {"ok": False, "error": "profile_not_found"}
            row = session.execute(
                select(AutomationGrant).where(
                    AutomationGrant.user_id == self.user_id,
                    AutomationGrant.account_id == account_id,
                    AutomationGrant.profile_id == profile_id,
                    AutomationGrant.channel == channel,
                )
            ).scalar_one_or_none()
            if row is None:
                row = AutomationGrant(
                    grant_id=f"grant:{uuid.uuid4().hex}", user_id=self.user_id,
                    account_id=account_id, profile_id=profile_id, channel=channel,
                    created_at=_now(), updated_at=_now(),
                )
                session.add(row)
            row.scope = _canonical(scope or {})
            row.daily_limit = daily_limit
            row.weekly_limit = weekly_limit
            row.max_per_company = max_per_company
            row.expires_at = expires_at
            row.revoked_at = None
            row.updated_at = _now()
            session.commit()
            return {"ok": True, "grant_id": row.grant_id, "expires_at": expires_at.isoformat()}

    def revoke_auto(self, grant_id: str, *, allow_write: bool = False) -> dict[str, Any]:
        if not allow_write:
            return {"ok": False, "error": "write_not_allowed"}
        with self.sessions() as session:
            row = session.execute(
                select(AutomationGrant).where(
                    AutomationGrant.user_id == self.user_id, AutomationGrant.grant_id == grant_id
                )
            ).scalar_one_or_none()
            if row is None:
                return {"ok": False, "error": "grant_not_found"}
            row.revoked_at = _now()
            row.updated_at = _now()
            session.commit()
        return {"ok": True, "grant_id": grant_id, "revoked": True}

    def list_grants(self) -> list[dict[str, Any]]:
        with self.sessions() as session:
            rows = session.execute(
                select(AutomationGrant).where(AutomationGrant.user_id == self.user_id)
            ).scalars().all()
            return [
                {
                    "grant_id": row.grant_id, "account_id": row.account_id,
                    "profile_id": row.profile_id, "channel": row.channel,
                    "scope": row.scope, "daily_limit": row.daily_limit,
                    "weekly_limit": row.weekly_limit, "max_per_company": row.max_per_company,
                    "expires_at": row.expires_at.isoformat() if row.expires_at else "",
                    "revoked": bool(row.revoked_at),
                }
                for row in rows
            ]

    def status(self, application_id: int | None = None) -> dict[str, Any]:
        with self.sessions() as session:
            if application_id is not None:
                app = self._get_app(session, application_id)
                if app is None:
                    return {"ok": False, "error": "application_not_found"}
                events = session.execute(
                    select(ApplicationEvent).where(
                        ApplicationEvent.user_id == self.user_id,
                        ApplicationEvent.application_id == application_id,
                    ).order_by(ApplicationEvent.id)
                ).scalars().all()
                return {
                    "ok": True,
                    "application": {
                        "id": app.id, "job_id": app.job_id, "status": app.status,
                        "channel": app.channel, "recipient": app.recipient,
                    },
                    "events": [{"type": e.event_type, "payload": e.payload} for e in events],
                }
            state = session.execute(
                select(AutomationState).where(AutomationState.user_id == self.user_id)
            ).scalar_one_or_none()
            rows = session.execute(
                select(Application.id, Application.status, Application.job_id).where(
                    Application.user_id == self.user_id
                )
            ).all()
            return {
                "ok": True,
                "automation": {
                    "mode": state.mode if state else "MANUAL",
                    "paused": state.paused if state else True,
                    "max_per_day": state.max_per_day if state else 0,
                    "sent_today": state.sent_today if state else 0,
                    "grants": self.list_grants(),
                },
                "applications": [
                    {"id": r[0], "status": r[1], "job_id": r[2]} for r in rows
                ],
            }
