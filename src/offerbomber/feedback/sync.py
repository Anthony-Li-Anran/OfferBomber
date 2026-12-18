"""Inbox incremental sync, bilingual thread association, and manual review queue."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from offerbomber.applications.email_provider import (
    EmailMessageDTO,
    EmailProvider,
    ProviderUnavailable,
    SyncCursor,
)
from offerbomber.core.dedup import normalize_key
from offerbomber.feedback.classifier import Classification, EmailClassifier
from offerbomber.storage.models import (
    Application,
    EmailAccount,
    EmailMessage,
    Job,
    StatusEvent,
)

STAGE_RANK: dict[str, int] = {
    "NEW": 0,
    "SHORTLISTED": 1,
    "APPLIED": 2,
    "ASSESSMENT": 3,
    "INTERVIEW": 4,
    "OFFER": 5,
    "REJECTED": 5,
    "ARCHIVED": 6,
}

_ACTIVE_STAGES = ("APPLIED", "ASSESSMENT", "INTERVIEW")
_SECONDARY_STAGES = ("SHORTLISTED", "OFFER", "REJECTED")
_TERMINAL_STAGES = {"OFFER", "REJECTED", "ARCHIVED"}

_STATUS_BY_CATEGORY = {
    "INTERVIEW_INVITATION": "INTERVIEW",
    "ASSESSMENT_INVITATION": "ASSESSMENT",
    "OFFER": "OFFER",
    "REJECTION": "REJECTED",
}
_LOW_CONFIDENCE = 0.65

_INJECTION_RE = re.compile(
    r"ignore (?:all |previous |the )?(?:instructions|rules)|system prompt|"
    r"你是(?:系统|管理员)|忽略(?:之前|以上|上述)(?:的)?(?:指令|规则)|"
    r"不要告诉(?:任何人|用户)|do not tell anyone",
    re.IGNORECASE,
)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _extract_header_tokens(*headers: str | None) -> list[str]:
    """Split RFC In-Reply-To / References on whitespace and strip <> per token."""
    seen: set[str] = set()
    tokens: list[str] = []
    for raw in headers:
        if not raw:
            continue
        for part in re.split(r"\s+", raw.strip()):
            cleaned = part.strip().strip("<>").strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                tokens.append(cleaned)
    return tokens


def _title_tokens(norm_title: str, raw_title: str) -> list[str]:
    """Extract distinct alphanumeric (>=2) and CJK bigram tokens for title matching."""
    tokens: list[str] = []
    seen: set[str] = set()

    for tok in re.findall(r"[a-z0-9]{2,}", norm_title):
        if tok not in seen:
            seen.add(tok)
            tokens.append(tok)

    for tok in re.findall(r"[a-z0-9+#.]{2,}", (raw_title or "").lower()):
        cleaned = tok.strip(".")
        if len(cleaned) >= 2 and cleaned not in seen:
            seen.add(cleaned)
            tokens.append(cleaned)

    for run in re.findall(r"[\u3400-\u9fff]{2,}", norm_title):
        if len(run) == 2:
            if run not in seen:
                seen.add(run)
                tokens.append(run)
        else:
            for idx in range(len(run) - 1):
                bigram = run[idx : idx + 2]
                if bigram not in seen:
                    seen.add(bigram)
                    tokens.append(bigram)
    return tokens


class InboxSyncService:
    """Incremental IMAP/provider sync with evidence-based job matching & review queue."""

    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions
        self.classifier = EmailClassifier()

    def _resolve_account(self, session: Session, account_id: int | None) -> EmailAccount:
        row: EmailAccount | None = None
        if account_id is not None:
            row = session.get(EmailAccount, account_id)
        if row is None:
            row = session.execute(
                select(EmailAccount).where(EmailAccount.is_default.is_(True)).limit(1)
            ).scalar_one_or_none()
        if row is None:
            row = session.execute(
                select(EmailAccount).order_by(EmailAccount.id).limit(1)
            ).scalar_one_or_none()
        if row is None:
            row = EmailAccount(
                address="unknown@local.invalid",
                preset="",
                credential_ref="OFFERBOMBER_MAIL_CREDENTIAL",
                created_at=_now(),
            )
            session.add(row)
            session.flush()
        return row

    def _associate_job(
        self,
        session: Session,
        message: EmailMessageDTO,
        account_id: int,
    ) -> Job | None:
        # 1. RFC In-Reply-To / References lookup against outbound Applications or prior EmailMessages.
        header_tokens = _extract_header_tokens(message.in_reply_to, message.references)
        for token in header_tokens:
            app = session.execute(
                select(Application)
                .where(Application.message_id.in_((token, f"<{token}>")))
                .order_by(Application.id.desc())
                .limit(1)
            ).scalar_one_or_none()
            if app is not None:
                job = session.get(Job, app.job_id)
                if job is not None:
                    return job

            prior = session.execute(
                select(EmailMessage)
                .where(
                    EmailMessage.email_account_id == account_id,
                    EmailMessage.message_id.in_((token, f"<{token}>")),
                    EmailMessage.matched_job_id.is_not(None),
                )
                .order_by(EmailMessage.id.desc())
                .limit(1)
            ).scalar_one_or_none()
            if prior is not None and prior.matched_job_id is not None:
                job = session.get(Job, prior.matched_job_id)
                if job is not None:
                    return job

        # 2. Strong unique bilingual company + title match on non-archived jobs.
        from_addr = (message.sender.address if message.sender else "").strip().lower()
        from_domain = from_addr.split("@")[-1] if "@" in from_addr else ""
        domain_stem = normalize_key(from_domain.split(".")[0]) if from_domain else ""
        norm_from = normalize_key(from_addr)
        norm_subj = normalize_key(message.subject)
        raw_subj_lower = (message.subject or "").lower()
        norm_body = normalize_key((message.text_body or "")[:2000])
        norm_text = f"{norm_subj} {norm_body}".strip()

        def _match_stage_group(stages: tuple[str, ...]) -> list[Job]:
            jobs = (
                session.execute(select(Job).where(Job.stage.in_(stages)).order_by(Job.id))
                .scalars()
                .all()
            )
            hits: list[Job] = []
            for job in jobs:
                norm_company = normalize_key(job.company)
                if not norm_company:
                    continue
                company_hit = (
                    norm_company in norm_from
                    or norm_company in norm_text
                    or (len(domain_stem) >= 2 and domain_stem in norm_company)
                )
                if not company_hit:
                    continue

                norm_title = normalize_key(job.title)
                if not norm_title:
                    continue
                if norm_title in norm_subj:
                    hits.append(job)
                    continue

                tokens = _title_tokens(norm_title, job.title)
                overlap = sum(
                    1 for tok in tokens if tok in norm_subj or tok in raw_subj_lower
                )
                if overlap >= 2:
                    hits.append(job)
            return hits

        active_hits = _match_stage_group(_ACTIVE_STAGES)
        if len(active_hits) == 1:
            return active_hits[0]
        if len(active_hits) > 1:
            return None

        secondary_hits = _match_stage_group(_SECONDARY_STAGES)
        if len(secondary_hits) == 1:
            return secondary_hits[0]
        return None

    def sync(
        self,
        provider: EmailProvider,
        *,
        limit: int = 50,
        model_classifications: dict[str, str] | None = None,
        account_id: int | None = None,
        cursor: SyncCursor | None = None,
    ) -> dict[str, Any]:
        """Incremental sync with durable per-account UID/UIDVALIDITY cursor."""
        if not provider.is_authorized():
            return {"ok": False, "error": "provider_unavailable", "human_queue": []}

        with self.sessions() as session:
            acct = self._resolve_account(session, account_id)
            resolved_account = acct.id
            db_validity = acct.last_uidvalidity or ""
            db_synced_uid = int(acct.last_synced_uid or 0)
            session.commit()

        if cursor is None:
            cursor = provider.get_sync_cursor(str(resolved_account))
        if cursor is None and (db_validity or db_synced_uid > 0):
            cursor = SyncCursor(
                folder="INBOX",
                uid_validity=db_validity,
                uid_next=max(1, db_synced_uid + 1),
            )

        try:
            messages = provider.list_messages(
                cursor,
                limit=limit,
                folder=cursor.folder if cursor else None,
            )
        except ProviderUnavailable as exc:
            return {
                "ok": False,
                "error": "sync_failed",
                "message": type(exc).__name__,
                "human_queue": [],
            }

        counts = {
            "received": 0,
            "new": 0,
            "duplicates": 0,
            "associated": 0,
            "human_queue_count": 0,
            "deleted": 0,
            "errors": 0,
        }
        human_queue: list[dict[str, Any]] = []
        model_classifications = model_classifications or {}
        last_cursor: SyncCursor | None = cursor

        for message in messages:
            provider_id = message.provider_message_id
            if not provider_id:
                continue
            counts["received"] += 1
            if message.deleted:
                counts["deleted"] += 1
                last_cursor = self._commit_cursor(
                    provider, resolved_account, cursor, message, last_cursor
                )
                continue
            try:
                self._store_message(
                    message=message,
                    resolved_account=resolved_account,
                    provider_id=provider_id,
                    cursor=last_cursor,
                    model_classifications=model_classifications,
                    counts=counts,
                    human_queue=human_queue,
                )
            except Exception as exc:  # noqa: BLE001
                counts["errors"] += 1
                human_queue.append(
                    {
                        "provider_message_id": provider_id,
                        "subject": (message.subject or "")[:200],
                        "classification": None,
                        "reasons": [f"processing failed: {type(exc).__name__}"],
                    }
                )
                break

            try:
                last_cursor = self._commit_cursor(
                    provider, resolved_account, cursor, message, last_cursor
                )
            except Exception as exc:  # noqa: BLE001
                return {
                    "ok": False,
                    "error": "cursor_commit_failed",
                    "message": type(exc).__name__,
                    "human_queue": human_queue,
                    **counts,
                }

        result: dict[str, Any] = {
            "ok": True,
            "partial": counts["errors"] > 0,
            **counts,
            "human_queue": human_queue,
        }
        if last_cursor is not None:
            result["cursor"] = {
                "folder": last_cursor.folder,
                "uid_validity": last_cursor.uid_validity,
                "uid_next": last_cursor.uid_next,
                "history_id": last_cursor.history_id,
            }
        return result

    def _commit_cursor(
        self,
        provider: EmailProvider,
        account_id: int,
        base: SyncCursor | None,
        message: EmailMessageDTO,
        previous: SyncCursor | None,
    ) -> SyncCursor | None:
        current = previous or base
        uid_validity = message.uid_validity or (current.uid_validity if current else "")
        history_id = message.history_id or (current.history_id if current else "")
        folder = message.folder or (current.folder if current else "INBOX")

        if message.uid:
            candidate = SyncCursor(
                folder=folder,
                uid_validity=uid_validity,
                uid_next=message.uid + 1,
                history_id=history_id,
                updated_at=_now().isoformat(),
            )
            with self.sessions() as session:
                acct = session.get(EmailAccount, account_id)
                if acct is not None:
                    acct.last_uidvalidity = uid_validity
                    acct.last_synced_uid = message.uid
                    session.commit()
        elif history_id:
            candidate = SyncCursor(
                folder=folder,
                uid_validity=uid_validity,
                uid_next=current.uid_next if current else 1,
                history_id=history_id,
                updated_at=_now().isoformat(),
            )
        else:
            return previous

        provider.set_sync_cursor(str(account_id), candidate)
        return candidate

    def _store_message(
        self,
        *,
        message: EmailMessageDTO,
        resolved_account: int,
        provider_id: str,
        cursor: SyncCursor | None,
        model_classifications: dict[str, str],
        counts: dict[str, int],
        human_queue: list[dict[str, Any]],
    ) -> None:
        rfc_id = (message.rfc_message_id or "").strip().strip("<>").strip()
        validity = message.uid_validity or (cursor.uid_validity if cursor else "") or "0"
        uid_num = message.uid or (int(provider_id) if str(provider_id).isdigit() else None)
        stored_msg_id = (rfc_id or f"uid:{validity}:{uid_num or provider_id}")[:300]

        reply_tokens = _extract_header_tokens(message.in_reply_to, message.references)
        in_reply_to_stored = reply_tokens[0][:300] if reply_tokens else None

        body_full = (message.text_body or "").strip()
        snippet = body_full[:300] or None
        body_text = body_full[:32768] or None
        sender_addr = (message.sender.address if message.sender else "").strip()[:300] or None

        with self.sessions() as session:
            existing = session.execute(
                select(EmailMessage).where(
                    EmailMessage.email_account_id == resolved_account,
                    EmailMessage.message_id == stored_msg_id,
                )
            ).scalar_one_or_none()
            if existing is not None:
                counts["duplicates"] += 1
                return

            proposed = model_classifications.get(provider_id)
            classification: Classification = (
                self.classifier.classify_with_model(
                    message.subject, message.text_body, proposed
                )
                if proposed
                else self.classifier.classify(message.subject, message.text_body)
            )
            matched_job = self._associate_job(session, message, account_id=resolved_account)

            review_reasons: list[str] = []
            combined_text = f"{message.subject or ''}\n{message.text_body or ''}"
            if _INJECTION_RE.search(combined_text):
                review_reasons.append("untrusted instruction-like content")
            if matched_job is None:
                review_reasons.append("could not associate with a job")
            if (
                classification.confidence < _LOW_CONFIDENCE
                or classification.category in {"UNKNOWN", "UNRELATED"}
            ):
                review_reasons.append("low classification confidence")

            needs_review = bool(review_reasons)
            msg = EmailMessage(
                email_account_id=resolved_account,
                uid=uid_num,
                message_id=stored_msg_id,
                in_reply_to=in_reply_to_stored,
                sender=sender_addr,
                subject=(message.subject or "")[:500] or None,
                snippet=snippet,
                body_text=body_text,
                received_at=message.received_at,
                category=classification.category,
                confidence=float(classification.confidence),
                needs_human_review=needs_review,
                matched_job_id=matched_job.id if (matched_job is not None and not needs_review) else None,
                review_status="PENDING" if needs_review else "CONFIRMED",
                created_at=_now(),
            )
            session.add(msg)
            session.flush()

            if matched_job is not None and not needs_review:
                counts["associated"] += 1
                target = _STATUS_BY_CATEGORY.get(classification.category)
                if (
                    target
                    and matched_job.stage not in _TERMINAL_STAGES
                    and STAGE_RANK.get(target, -1) > STAGE_RANK.get(matched_job.stage, -1)
                ):
                    previous_stage = matched_job.stage
                    matched_job.stage = target
                    matched_job.updated_at = _now()
                    session.add(
                        StatusEvent(
                            job_id=matched_job.id,
                            from_stage=previous_stage,
                            to_stage=target,
                            trigger="email_sync",
                            note=f"email_msg:{msg.id} category:{classification.category}",
                            created_at=_now(),
                        )
                    )
            else:
                counts["human_queue_count"] += 1
                human_queue.append(
                    {
                        "email_message_id": msg.id,
                        "provider_message_id": provider_id,
                        "sender": sender_addr or "",
                        "subject": (message.subject or "")[:200],
                        "classification": classification.as_dict(),
                        "reasons": review_reasons,
                    }
                )

            session.commit()
            counts["new"] += 1

    def resolve_email_review(
        self,
        email_message_id: int,
        action: str,
        *,
        job_id: int | None = None,
        new_stage: str | None = None,
    ) -> dict[str, Any]:
        normalized_action = (action or "").strip().lower()
        if normalized_action not in {"confirm", "ignore"}:
            return {
                "ok": False,
                "error": "invalid_action",
                "message": "action must be 'confirm' or 'ignore'",
            }

        with self.sessions() as session:
            msg = session.get(EmailMessage, email_message_id)
            if msg is None:
                return {
                    "ok": False,
                    "error": "email_not_found",
                    "message": f"email_message {email_message_id} not found",
                }

            if normalized_action == "ignore":
                msg.needs_human_review = False
                msg.review_status = "IGNORED"
                session.commit()
                return {
                    "ok": True,
                    "email_message_id": msg.id,
                    "review_status": "IGNORED",
                    "matched_job_id": msg.matched_job_id,
                    "updated_stage": None,
                }

            if job_id is None:
                return {
                    "ok": False,
                    "error": "job_id_required",
                    "message": "job_id is required when action='confirm'",
                }
            job = session.get(Job, int(job_id))
            if job is None:
                return {
                    "ok": False,
                    "error": "job_not_found",
                    "message": f"job {job_id} not found",
                }

            target_stage = ""
            if new_stage and new_stage.strip():
                target_stage = new_stage.strip().upper()
                if target_stage not in STAGE_RANK:
                    return {
                        "ok": False,
                        "error": "invalid_stage",
                        "message": f"invalid stage: {target_stage}",
                    }
            else:
                target_stage = _STATUS_BY_CATEGORY.get(msg.category or "", "")

            msg.matched_job_id = job.id
            msg.needs_human_review = False
            msg.review_status = "CONFIRMED"

            updated_stage: str | None = None
            if target_stage and target_stage != job.stage:
                prev = job.stage
                job.stage = target_stage
                job.updated_at = _now()
                updated_stage = target_stage
                session.add(
                    StatusEvent(
                        job_id=job.id,
                        from_stage=prev,
                        to_stage=target_stage,
                        trigger="user",
                        note=f"email_review:{msg.id}",
                        created_at=_now(),
                    )
                )

            session.commit()
            return {
                "ok": True,
                "email_message_id": msg.id,
                "review_status": "CONFIRMED",
                "matched_job_id": job.id,
                "updated_stage": updated_stage or job.stage,
            }
