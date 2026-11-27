"""Inbox sync, thread association and recruitment-event extraction (Phase 5/4.1).

Association is evidence-based: account-scoped thread id, RFC In-Reply-To /
References, outbound Message-ID, or a strong (company + title) match. Ambiguous
or low-confidence mail enters the human queue and never changes application
state. Message bodies are untrusted data, never instructions.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from ..applications.email_provider import (
    EmailAddress, EmailMessageDTO, EmailProvider, ProviderUnavailable, SyncCursor,
)
from ..storage.models import (
    Application, ApplicationDraft, ApplicationEvent, EmailAccount, EmailMessage,
    EmailThread, Job, RecruitmentEvent,
)
from .classifier import CATEGORIES, Classification, EmailClassifier

_STATUS_BY_CATEGORY = {
    "INTERVIEW_INVITATION": "INTERVIEW",
    "ASSESSMENT_INVITATION": "ASSESSMENT",
    "OFFER": "OFFER",
    "REJECTION": "REJECTED",
}
_LOW_CONFIDENCE = 0.65

_DT_PATTERNS = [
    re.compile(r"(20\d{2}[-/]\d{1,2}[-/]\d{1,2})\s+(\d{1,2}:\d{2})\s*\(?(GMT[+-]\d{1,2}|UTC[+-]\d{1,2}|GMT|UTC|CET|EST|PST|[A-Z]{2,5}/[A-Za-z_]+)\)?", re.I),
    re.compile(r"(\d{1,2}\s*(?:January|February|March|April|May|June|July|August|September|October|November|December)\s*20\d{2})[,\s]+(\d{1,2}:\d{2}\s*[AP]M)\s*\(?(GMT[+-]\d{1,2}|UTC[+-]\d{1,2}|GMT|UTC|CET|EST|PST|[A-Z]{2,5}/[A-Za-z_]+)\)?", re.I),
    re.compile(r"(20\d{2}年\d{1,2}月\d{1,2}日)\s*(\d{1,2}:\d{2})\s*(北京时间|GMT[+-]\d{1,2}|GMT|UTC|[A-Za-z_]+/[A-Za-z_]+)?"),
]


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def parse_event_time(text: str, default_tz: str = "UTC") -> tuple[datetime | None, str]:
    """Parse a datetime; return (naive_utc, tz_name). No tz -> default_tz only."""
    for pattern in _DT_PATTERNS:
        match = pattern.search(text or "")
        if not match:
            continue
        date_part, time_part = match.group(1), match.group(2)
        tz_name = (match.group(3) or default_tz).strip()
        tz_map = {
            "GMT": "UTC", "UTC": "UTC", "CET": "Europe/Paris", "EST": "America/New_York",
            "PST": "America/Los_Angeles", "北京时间": "Asia/Shanghai",
        }
        offset_match = re.match(r"(?:GMT|UTC)([+-])(\d{1,2})$", tz_name, re.I)
        if offset_match:
            from datetime import timedelta
            sign = 1 if offset_match.group(1) == "+" else -1
            tz = timezone(sign * timedelta(hours=int(offset_match.group(2))))
        else:
            tz_name = tz_map.get(tz_name, tz_name)
            try:
                tz = ZoneInfo(tz_name)
            except ZoneInfoNotFoundError:
                return None, ""
        cleaned_date = date_part.replace("年", "-").replace("月", "-").replace("日", "")
        for sep in ("/", "-"):
            cleaned_date = cleaned_date.replace(sep, "-")
        cleaned_time = time_part.strip().upper().replace("：", ":")
        try:
            fmt = "%Y-%m-%d %H:%M"
            naive = datetime.strptime(f"{cleaned_date} {cleaned_time}", fmt)
            if "AM" in cleaned_time or "PM" in cleaned_time:
                naive = datetime.strptime(f"{cleaned_date} {cleaned_time}", "%Y-%m-%d %I:%M %p")
            aware = naive.replace(tzinfo=tz)
            return aware.astimezone(timezone.utc).replace(tzinfo=None), tz_name
        except ValueError:
            continue
    return None, ""


class InboxSyncService:
    def __init__(self, sessions: sessionmaker, *, user_id: str = "default") -> None:
        self.sessions = sessions
        self.user_id = user_id
        self.classifier = EmailClassifier()

    def _resolve_account(self, session, account_id: int | None) -> int:
        if account_id is not None:
            row = session.get(EmailAccount, account_id)
            if row is not None and row.user_id == self.user_id:
                return row.id
        row = session.execute(
            select(EmailAccount).where(
                EmailAccount.user_id == self.user_id, EmailAccount.is_default.is_(True)
            ).limit(1)
        ).scalar_one_or_none()
        if row is None:
            row = session.execute(
                select(EmailAccount).where(EmailAccount.user_id == self.user_id).limit(1)
            ).scalar_one_or_none()
        if row is None:
            row = EmailAccount(
                user_id=self.user_id, email="unknown@local.invalid", provider="imap_smtp",
                credential_ref="OFFERBOMBER_MAIL_CREDENTIAL", status="UNCONFIGURED",
                created_at=_now(), updated_at=_now(),
            )
            session.add(row)
            session.flush()
        return row.id

    def _associate(
        self,
        session,
        message: EmailMessageDTO | str,
        subject: str | None = None,
        thread_id: str | None = None,
        body: str | None = None,
        account_id: int | None = None,
    ) -> Application | None:
        # Backward-compatible private-call shape used by existing regression tests.
        if isinstance(message, str):
            message = EmailMessageDTO(
                provider="legacy", account_id=str(account_id or "default"),
                provider_message_id="legacy", thread_id=thread_id or "",
                sender=EmailAddress(name="", address=message),
                subject=subject or "", text_body=body or "",
            )
            account_id = None
        candidates: list[Application] = []
        if message.thread_id:
            thread = session.execute(
                select(EmailThread).where(
                    EmailThread.user_id == self.user_id,
                    EmailThread.account_id == account_id,
                    EmailThread.provider_thread_id == message.thread_id,
                )
            ).scalar_one_or_none()
            if thread and thread.application_id:
                app = session.get(Application, thread.application_id)
                if app and app.user_id == self.user_id:
                    return app
        header_ids = [
            value.strip("<>") for value in (message.in_reply_to, message.references) if value
        ]
        for header_id in header_ids:
            prior = session.execute(
                select(EmailMessage).where(
                    EmailMessage.user_id == self.user_id,
                    EmailMessage.account_id == account_id,
                    EmailMessage.rfc_message_id == header_id,
                )
            ).scalar_one_or_none()
            if prior and prior.application_id:
                app = session.get(Application, prior.application_id)
                if app and app.user_id == self.user_id:
                    return app
        from_addr = message.sender.address if message.sender else ""
        title_tokens = {t.lower() for t in re.findall(r"[A-Za-z0-9+#.]{3,}", message.subject) if len(t) > 3}
        if title_tokens:
            rows = session.execute(
                select(Application).where(Application.user_id == self.user_id)
            ).scalars().all()
            for app in rows:
                job = session.get(Job, app.job_id)
                if not job:
                    continue
                company_hit = job.company.lower() in (from_addr + " " + message.subject).lower()
                title_hit = any(t in job.title.lower() for t in title_tokens) or any(
                    w in message.subject.lower() for w in job.title.lower().split()[:3] if len(w) > 3
                )
                if company_hit and title_hit:
                    candidates.append(app)
        if len(candidates) == 1:
            return candidates[0]
        return None

    def sync(
        self,
        provider: EmailProvider,
        *,
        since_iso: str | None = None,
        limit: int = 50,
        model_classifications: dict[str, str] | None = None,
        account_id: int | None = None,
        cursor: SyncCursor | None = None,
    ) -> dict[str, Any]:
        """Incremental sync with durable per-account cursor and account isolation."""
        if not provider.is_authorized():
            return {"ok": False, "error": "provider_unavailable", "human_queue": []}
        try:
            messages = provider.list_messages(cursor, limit=limit)
        except ProviderUnavailable as exc:
            return {"ok": False, "error": "sync_failed", "message": type(exc).__name__}

        counts = {"received": 0, "new": 0, "duplicates": 0, "associated": 0, "human_queue": 0}
        human_queue: list[dict[str, Any]] = []
        model_classifications = model_classifications or {}

        with self.sessions() as session:
            resolved_account = self._resolve_account(session, account_id)
            session.commit()

        for message in messages:
            provider_id = message.provider_message_id
            if not provider_id:
                continue
            counts["received"] += 1
            with self.sessions() as session:
                existing = session.execute(
                    select(EmailMessage).where(
                        EmailMessage.user_id == self.user_id,
                        EmailMessage.account_id == resolved_account,
                        EmailMessage.provider_message_id == provider_id,
                    )
                ).scalar_one_or_none()
                if existing:
                    counts["duplicates"] += 1
                    continue

                proposed = model_classifications.get(provider_id)
                classification: Classification = (
                    self.classifier.classify_with_model(message.subject, message.text_body, proposed)
                    if proposed else self.classifier.classify(message.subject, message.text_body)
                )
                app = self._associate(session, message, account_id=resolved_account)
                review_reasons: list[str] = []
                if app is None:
                    review_reasons.append("could not associate with an application")
                if classification.confidence < _LOW_CONFIDENCE:
                    review_reasons.append("low classification confidence")

                application_id = app.id if app else None
                if app is not None and not review_reasons:
                    counts["associated"] += 1
                    target = _STATUS_BY_CATEGORY.get(classification.category)
                    if target and app.status != target:
                        previous = app.status
                        app.status = target
                        app.updated_at = _now()
                        session.add(ApplicationEvent(
                            user_id=self.user_id,
                            application_id=app.id,
                            event_type=f"email_classification:{classification.category}",
                            payload=f'{{"from":"{previous}","confidence":{classification.confidence}}}',
                            created_at=_now(), updated_at=_now(),
                        ))

                msg = EmailMessage(
                    user_id=self.user_id,
                    account_id=resolved_account,
                    provider=getattr(provider, "name", "unknown"),
                    provider_message_id=provider_id,
                    thread_id=message.thread_id or None,
                    rfc_message_id=message.rfc_message_id or None,
                    in_reply_to=message.in_reply_to or None,
                    references_header=message.references or None,
                    direction="inbound",
                    from_addr=(message.sender.address if message.sender else "")[:300] or None,
                    to_addr=",".join(a.address for a in message.to) or None,
                    subject=message.subject[:500] or None,
                    body_preview=message.text_body[:1000] or None,
                    classification=classification.category,
                    application_id=application_id,
                    sent_at=message.received_at,
                    needs_review=bool(review_reasons),
                    created_at=_now(), updated_at=_now(),
                )
                session.add(msg)
                session.flush()
                if message.thread_id:
                    thread = session.execute(
                        select(EmailThread).where(
                            EmailThread.user_id == self.user_id,
                            EmailThread.account_id == resolved_account,
                            EmailThread.provider_thread_id == message.thread_id,
                        )
                    ).scalar_one_or_none()
                    if thread is None:
                        session.add(EmailThread(
                            user_id=self.user_id, account_id=resolved_account,
                            provider_thread_id=message.thread_id,
                            application_id=application_id,
                            last_message_at=message.received_at or _now(),
                            created_at=_now(), updated_at=_now(),
                        ))
                    else:
                        thread.last_message_at = message.received_at or _now()

                if app is not None and classification.category in {
                    "INTERVIEW_INVITATION", "ASSESSMENT_INVITATION", "SCHEDULING_REQUEST"
                }:
                    starts_at, tz = parse_event_time(message.subject + "\n" + message.text_body)
                    if not tz:
                        review_reasons.append("event timezone unknown")
                    job = session.get(Job, app.job_id)
                    session.add(RecruitmentEvent(
                        user_id=self.user_id,
                        application_id=app.id,
                        company=job.company if job else None,
                        title=job.title if job else None,
                        event_type=(
                            "interview" if classification.category == "INTERVIEW_INVITATION"
                            else "assessment"
                        ),
                        starts_at=starts_at,
                        timezone=tz or None,
                        meeting_url=(
                            re.search(r"https?://\S+", message.text_body).group(0)
                            if re.search(r"https?://\S+", message.text_body) else None
                        ),
                        confirmed=bool(starts_at and tz),
                        evidence_message_id=msg.id,
                        created_at=_now(), updated_at=_now(),
                    ))

                if review_reasons:
                    msg.needs_review = True
                    counts["human_queue"] += 1
                    human_queue.append({
                        "provider_message_id": provider_id,
                        "subject": message.subject[:200],
                        "classification": classification.as_dict(),
                        "reasons": review_reasons,
                    })
                session.commit()
                counts["new"] += 1

        result: dict[str, Any] = {"ok": True, **counts, "human_queue": human_queue}
        new_cursor = self._advance_cursor(provider, cursor, messages)
        if new_cursor is not None:
            result["cursor"] = {
                "folder": new_cursor.folder,
                "uid_validity": new_cursor.uid_validity,
                "uid_next": new_cursor.uid_next,
                "history_id": new_cursor.history_id,
            }
        return result

    @staticmethod
    def _advance_cursor(
        provider: EmailProvider, cursor: SyncCursor | None, messages: list[EmailMessageDTO]
    ) -> SyncCursor | None:
        # Providers persist their own cursor in set_sync_cursor(); here we only
        # expose a summary so callers can audit the returned value.
        try:
            return provider.get_sync_cursor("current", cursor.folder if cursor else "INBOX")
        except Exception:
            return None
