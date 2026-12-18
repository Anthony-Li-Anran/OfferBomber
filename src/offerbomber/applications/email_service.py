"""Unified v1 mailbox service over the 8-table EmailAccount/EmailMessage schema."""

from __future__ import annotations

import hashlib
import imaplib
import smtplib
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from offerbomber.applications.email_presets import (
    PRESETS,
    EmailPreset,
    preset_for_address,
)
from offerbomber.applications.email_provider import (
    AuthConfig,
    CredentialStore,
    EmailMessageDTO,
    EmailProvider,
    ImapSmtpProvider,
    IncomingConfig,
    OutgoingConfig,
    PreparedMessage,
    ProviderCapability,
    ProviderUnavailable,
    SentMessage,
    SyncCursor,
    is_valid_email,
)
from offerbomber.config import Settings
from offerbomber.feedback.classifier import EmailClassifier
from offerbomber.feedback.sync import InboxSyncService
from offerbomber.storage.models import EmailAccount, EmailMessage


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _addr_ref(address: str) -> str:
    digest = hashlib.sha256(address.strip().lower().encode("utf-8")).hexdigest()[:12].upper()
    return f"OFFERBOMBER_MAIL_{digest}"


class EmailService:
    """Manage email accounts, credentials (keyring/0600 file), doctor checks, and inbox sync."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        settings: Settings,
        *,
        credential_store: CredentialStore | None = None,
    ) -> None:
        self.sessions = sessions
        self.settings = settings
        self.credentials = credential_store or CredentialStore()
        self._sync = InboxSyncService(sessions)
        self._classifier = EmailClassifier()

    @staticmethod
    def _account_dict(row: EmailAccount) -> dict[str, Any]:
        return {
            "id": row.id,
            "account_id": row.id,
            "address": row.address,
            "preset": row.preset,
            "imap_host": row.imap_host,
            "imap_port": row.imap_port,
            "imap_security": row.imap_security,
            "smtp_host": row.smtp_host,
            "smtp_port": row.smtp_port,
            "smtp_security": row.smtp_security,
            "auth_method": row.auth_method,
            "credential_ref": row.credential_ref,
            "last_uidvalidity": row.last_uidvalidity,
            "last_synced_uid": row.last_synced_uid,
            "is_default": bool(row.is_default),
            "created_at": row.created_at.isoformat() if row.created_at else "",
        }

    def _resolve_account_row(
        self, session: Session, account_id: int | None = None
    ) -> EmailAccount | None:
        if account_id is not None:
            return session.get(EmailAccount, account_id)
        row = session.execute(
            select(EmailAccount).where(EmailAccount.is_default.is_(True)).limit(1)
        ).scalar_one_or_none()
        if row is None:
            row = session.execute(
                select(EmailAccount).order_by(EmailAccount.id).limit(1)
            ).scalar_one_or_none()
        return row

    def setup_account(
        self,
        address: str,
        *,
        preset: str = "",
        incoming: dict[str, Any] | None = None,
        outgoing: dict[str, Any] | None = None,
        auth_method: str | None = None,
        credential_ref: str | None = None,
        secret: str | None = None,
        backend: str = "auto",
        is_default: bool = True,
    ) -> dict[str, Any]:
        cleaned_addr = (address or "").strip()
        if not is_valid_email(cleaned_addr):
            return {
                "ok": False,
                "error": "invalid_address",
                "message": f"invalid email address: {address}",
            }

        preset_obj: EmailPreset | None = None
        if preset and preset.strip():
            preset_obj = PRESETS.get(preset.strip().lower())
        if preset_obj is None:
            preset_obj = preset_for_address(cleaned_addr)

        inc = dict(incoming or {})
        out = dict(outgoing or {})

        imap_host = str(
            inc.get("host") or (preset_obj.incoming.host if preset_obj else "")
        ).strip()
        imap_port = int(inc.get("port") or (preset_obj.incoming.port if preset_obj else 993))
        imap_security = str(
            inc.get("security") or (preset_obj.incoming.security if preset_obj else "ssl")
        ).strip().lower()

        smtp_host = str(
            out.get("host") or (preset_obj.outgoing.host if preset_obj else "")
        ).strip()
        smtp_port = int(out.get("port") or (preset_obj.outgoing.port if preset_obj else 465))
        smtp_security = str(
            out.get("security") or (preset_obj.outgoing.security if preset_obj else "ssl")
        ).strip().lower()

        resolved_auth = str(
            auth_method or (preset_obj.auth.method if preset_obj else "app_password")
        ).strip()

        with self.sessions() as session:
            existing = session.execute(
                select(EmailAccount).where(EmailAccount.address == cleaned_addr)
            ).scalar_one_or_none()

            if credential_ref and credential_ref.strip():
                resolved_ref = credential_ref.strip()
            elif existing is not None and existing.credential_ref:
                resolved_ref = existing.credential_ref
            elif preset_obj is not None and preset_obj.auth.credential_ref:
                conflict = session.execute(
                    select(EmailAccount).where(
                        EmailAccount.credential_ref == preset_obj.auth.credential_ref,
                        EmailAccount.address != cleaned_addr,
                    )
                ).scalar_one_or_none()
                resolved_ref = (
                    _addr_ref(cleaned_addr)
                    if conflict is not None
                    else preset_obj.auth.credential_ref
                )
            else:
                resolved_ref = _addr_ref(cleaned_addr)

        try:
            CredentialStore._safe_name(resolved_ref)
        except ProviderUnavailable as exc:
            return {"ok": False, "error": "invalid_credential_ref", "message": str(exc)}

        chosen_backend = ""
        if secret is not None and secret != "":
            req_backend = (backend or "auto").strip().lower()
            if req_backend == "auto":
                chosen_backend = "keyring" if self.credentials.keyring_available() else "file"
            elif req_backend in {"keyring", "file"}:
                chosen_backend = req_backend
            else:
                return {
                    "ok": False,
                    "error": "unsupported_backend",
                    "message": f"unsupported credential backend: {backend}",
                }

            payload: dict[str, Any] = {"username": cleaned_addr}
            if resolved_auth == "oauth2":
                payload["access_token"] = secret
            else:
                payload["password"] = secret

            try:
                self.credentials.store(resolved_ref, payload, backend=chosen_backend)
            except ProviderUnavailable as exc:
                return {
                    "ok": False,
                    "error": "credential_store_failed",
                    "message": str(exc),
                }

        with self.sessions() as session:
            row = session.execute(
                select(EmailAccount).where(EmailAccount.address == cleaned_addr)
            ).scalar_one_or_none()
            has_any = (
                session.execute(select(EmailAccount.id).limit(1)).scalar_one_or_none()
                is not None
            )
            make_default = bool(is_default or not has_any)
            if make_default:
                session.execute(update(EmailAccount).values(is_default=False))

            if row is None:
                row = EmailAccount(
                    address=cleaned_addr,
                    created_at=_now(),
                )
                session.add(row)

            row.preset = preset_obj.key if preset_obj else (preset.strip().lower() if preset else "")
            row.imap_host = imap_host
            row.imap_port = imap_port
            row.imap_security = imap_security
            row.smtp_host = smtp_host
            row.smtp_port = smtp_port
            row.smtp_security = smtp_security
            row.auth_method = resolved_auth
            row.credential_ref = resolved_ref
            row.is_default = make_default
            session.commit()
            session.refresh(row)
            acct = self._account_dict(row)

        return {
            "ok": True,
            **acct,
            "account": acct,
            "credential_backend": chosen_backend or "existing",
        }

    def list_accounts(self) -> list[dict[str, Any]]:
        with self.sessions() as session:
            rows = (
                session.execute(
                    select(EmailAccount).order_by(EmailAccount.is_default.desc(), EmailAccount.id)
                )
                .scalars()
                .all()
            )
            return [self._account_dict(row) for row in rows]

    def get_account(self, account_id: int | None = None) -> dict[str, Any] | None:
        with self.sessions() as session:
            row = self._resolve_account_row(session, account_id)
            return self._account_dict(row) if row is not None else None

    def get_sync_cursor(self, account_id: int, folder: str = "INBOX") -> SyncCursor | None:
        with self.sessions() as session:
            row = session.get(EmailAccount, account_id)
            if row is None:
                return None
            return SyncCursor(
                folder=folder,
                uid_validity=row.last_uidvalidity or "",
                uid_next=max(1, int(row.last_synced_uid or 0) + 1),
            )

    def set_sync_cursor(self, account_id: int, cursor: SyncCursor) -> None:
        with self.sessions() as session:
            row = session.get(EmailAccount, account_id)
            if row is None:
                return
            row.last_uidvalidity = cursor.uid_validity or ""
            row.last_synced_uid = max(0, int(cursor.uid_next) - 1)
            session.commit()

    def provider(self, account_id: int | None = None) -> ImapSmtpProvider:
        with self.sessions() as session:
            row = self._resolve_account_row(session, account_id)
            if row is None:
                raise ProviderUnavailable("no email account configured")
            rid = row.id
            address = row.address
            preset_obj = PRESETS.get((row.preset or "").strip().lower())
            sent_folder = (
                preset_obj.incoming.sent_folder
                if preset_obj is not None and preset_obj.incoming.sent_folder
                else "Sent"
            )
            incoming = IncomingConfig(
                protocol="imap",
                host=row.imap_host,
                port=int(row.imap_port),
                security=row.imap_security,
                folder="INBOX",
                sent_folder=sent_folder,
            )
            outgoing = OutgoingConfig(
                protocol="smtp",
                host=row.smtp_host,
                port=int(row.smtp_port),
                security=row.smtp_security,
            )
            auth = AuthConfig(
                method=row.auth_method,
                credential_ref=row.credential_ref,
                username=address,
            )

        prov = ImapSmtpProvider(
            address,
            incoming,
            outgoing,
            auth,
            timeout=self.settings.email.timeout_seconds,
            allow_insecure_local=self.settings.email.allow_insecure_local,
            credential_store=self.credentials,
        )
        prov.get_sync_cursor = lambda _account, folder="INBOX", acc_id=rid: self.get_sync_cursor(
            acc_id, folder
        )
        prov.set_sync_cursor = lambda _account, cursor, acc_id=rid: self.set_sync_cursor(
            acc_id, cursor
        )
        return prov

    def doctor(self, account_id: int | None = None) -> dict[str, Any]:
        with self.sessions() as session:
            row = self._resolve_account_row(session, account_id)
            if row is None:
                return {
                    "ok": False,
                    "imap_ok": False,
                    "smtp_ok": False,
                    "detail": "no email account configured",
                    "capabilities": {},
                }
            rid = row.id
            address = row.address

        try:
            prov = self.provider(rid)
        except ProviderUnavailable as exc:
            return {
                "ok": False,
                "account_id": rid,
                "address": address,
                "imap_ok": False,
                "smtp_ok": False,
                "detail": str(exc),
                "capabilities": ProviderCapability(name="imap_smtp").as_dict(),
            }

        imap_ok = False
        smtp_ok = False
        details: list[str] = []

        try:
            imap_client = prov._imap()
            try:
                imap_client.logout()
            except (OSError, imaplib.IMAP4.error):
                pass
            imap_ok = True
        except (ProviderUnavailable, imaplib.IMAP4.error, OSError) as exc:
            details.append(f"imap: {type(exc).__name__}: {exc}")

        try:
            smtp_client = prov._smtp()
            try:
                smtp_client.quit()
            except (OSError, smtplib.SMTPException):
                try:
                    smtp_client.close()
                except OSError:
                    pass
            smtp_ok = True
        except (ProviderUnavailable, smtplib.SMTPException, OSError) as exc:
            details.append(f"smtp: {type(exc).__name__}: {exc}")

        return {
            "ok": imap_ok and smtp_ok,
            "account_id": rid,
            "address": address,
            "imap_ok": imap_ok,
            "smtp_ok": smtp_ok,
            "detail": "; ".join(details) if details else "imap and smtp healthy",
            "capabilities": prov.capabilities().as_dict(),
        }

    def disconnect(self, account_id: int) -> dict[str, Any]:
        with self.sessions() as session:
            row = session.get(EmailAccount, account_id)
            if row is None:
                return {"ok": False, "error": "account_not_found"}
            ref = row.credential_ref or ""
            was_default = bool(row.is_default)
            session.delete(row)
            session.flush()
            if was_default:
                newest = session.execute(
                    select(EmailAccount).order_by(EmailAccount.id.desc()).limit(1)
                ).scalar_one_or_none()
                if newest is not None:
                    newest.is_default = True
            session.commit()

        if ref:
            # Only delete the credential file/keyring entry if no other account shares it.
            with self.sessions() as session:
                still_used = (
                    session.execute(
                        select(EmailAccount.id)
                        .where(EmailAccount.credential_ref == ref)
                        .limit(1)
                    ).scalar_one_or_none()
                    is not None
                )
            if not still_used:
                try:
                    self.credentials.delete(ref)
                except ProviderUnavailable:
                    pass

        return {"ok": True, "account_id": account_id}

    def sync_inbox(
        self,
        account_id: int | None = None,
        *,
        limit: int = 50,
        model_classifications: dict[str, str] | None = None,
        provider_override: EmailProvider | None = None,
    ) -> dict[str, Any]:
        with self.sessions() as session:
            row = self._resolve_account_row(session, account_id)
            if row is None:
                return {"ok": False, "error": "no_email_account", "human_queue": []}
            rid = row.id
            cursor = SyncCursor(
                folder="INBOX",
                uid_validity=row.last_uidvalidity or "",
                uid_next=max(1, int(row.last_synced_uid or 0) + 1),
            )

        try:
            prov = provider_override or self.provider(rid)
        except ProviderUnavailable as exc:
            return {
                "ok": False,
                "error": "provider_unavailable",
                "message": str(exc),
                "human_queue": [],
            }

        return self._sync.sync(
            prov,
            account_id=rid,
            cursor=cursor,
            limit=limit,
            model_classifications=model_classifications,
        )

    def list_reviews(
        self, *, status: str = "PENDING", limit: int = 100
    ) -> list[dict[str, Any]]:
        with self.sessions() as session:
            stmt = select(EmailMessage)
            if status and status.strip().upper() != "ALL":
                stmt = stmt.where(EmailMessage.review_status == status.strip().upper())
            if status.strip().upper() == "PENDING":
                stmt = stmt.where(EmailMessage.needs_human_review.is_(True))
            rows = (
                session.execute(
                    stmt.order_by(EmailMessage.id.desc()).limit(max(1, min(int(limit), 500)))
                )
                .scalars()
                .all()
            )
            return [
                {
                    "id": row.id,
                    "email_account_id": row.email_account_id,
                    "uid": row.uid,
                    "message_id": row.message_id or "",
                    "in_reply_to": row.in_reply_to or "",
                    "sender": row.sender or "",
                    "subject": row.subject or "",
                    "snippet": row.snippet or "",
                    "body_text": row.body_text or "",
                    "received_at": row.received_at.isoformat() if row.received_at else "",
                    "category": row.category or "UNKNOWN",
                    "confidence": row.confidence,
                    "needs_human_review": bool(row.needs_human_review),
                    "matched_job_id": row.matched_job_id,
                    "review_status": row.review_status,
                    "created_at": row.created_at.isoformat() if row.created_at else "",
                }
                for row in rows
            ]

    def resolve_email_review(
        self,
        email_message_id: int,
        action: str,
        *,
        job_id: int | None = None,
        new_stage: str | None = None,
    ) -> dict[str, Any]:
        return self._sync.resolve_email_review(
            email_message_id, action, job_id=job_id, new_stage=new_stage
        )

    def send(
        self,
        message: PreparedMessage,
        idempotency_key: str,
        account_id: int | None = None,
    ) -> SentMessage:
        return self.provider(account_id).send(message, idempotency_key)

    def find_sent_message(
        self,
        *,
        rfc_message_id: str = "",
        subject: str = "",
        recipient: str = "",
        since: str = "",
        account_id: int | None = None,
    ) -> EmailMessageDTO | None:
        try:
            return self.provider(account_id).find_sent_message(
                rfc_message_id=rfc_message_id,
                subject=subject,
                recipient=recipient,
                since=since,
            )
        except ProviderUnavailable:
            return None
