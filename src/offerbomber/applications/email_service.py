"""Unified mailbox service: one provider-agnostic entry point for CLI/MCP."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from ..config import Settings
from ..feedback.classifier import EmailClassifier
from ..feedback.sync import InboxSyncService
from ..notifications.provider import LocalFileProvider, NotificationMessage, NotificationService
from ..storage.models import (
    EmailAccount, EmailMessage, EmailSyncCursor, RecruitmentEvent,
)
from .email_provider import (
    AuthConfig, BaseEmailProvider, CredentialStore, DraftResult, EmailMessageDTO,
    EmailProvider, GmailOAuthProvider, ImapSmtpProvider, IncomingConfig,
    OutgoingConfig, PreparedMessage, ProviderCapability, ProviderUnavailable,
    SentMessage, SyncCursor, UnsupportedOperation,
)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _canonical(value: dict[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class EmailService:
    def __init__(self, sessions: sessionmaker, settings: Settings, *, user_id: str = "default") -> None:
        self.sessions = sessions
        self.settings = settings
        self.user_id = user_id
        self.credentials = CredentialStore()
        self._sync = InboxSyncService(sessions, user_id=user_id)
        self._classifier = EmailClassifier()
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        with self.sessions() as session:
            bind = session.get_bind()
            for model in (EmailAccount, EmailSyncCursor, EmailMessage, RecruitmentEvent):
                model.__table__.create(bind=bind, checkfirst=True)

    # ---------------- account registry ----------------

    def ensure_config_accounts(self) -> None:
        """Import configured accounts into the user-scoped registry once."""
        for item in self.settings.email.accounts:
            with self.sessions() as session:
                existing = session.execute(
                    select(EmailAccount).where(
                        EmailAccount.user_id == self.user_id,
                        EmailAccount.email == item.account,
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    continue
                session.add(EmailAccount(
                    user_id=self.user_id,
                    provider=item.provider,
                    email=item.account,
                    preset=item.preset,
                    incoming_config=_canonical(item.incoming.model_dump()),
                    outgoing_config=_canonical(item.outgoing.model_dump()),
                    auth_method=item.auth.method,
                    credential_ref=item.auth.credential_ref,
                    is_default=item.is_default or not item.account,
                    send_enabled=item.send_enabled,
                    receive_enabled=item.receive_enabled,
                    status="DISCONNECTED",
                    created_at=_now(), updated_at=_now(),
                ))
                session.commit()

    def add_account(
        self,
        account: str,
        *,
        provider: str = "imap_smtp",
        preset: str = "",
        incoming: dict[str, Any] | None = None,
        outgoing: dict[str, Any] | None = None,
        auth_method: str = "app_password",
        credential_ref: str = "",
        is_default: bool = False,
        send_enabled: bool = True,
        receive_enabled: bool = True,
    ) -> dict[str, Any]:
        with self.sessions() as session:
            row = session.execute(
                select(EmailAccount).where(
                    EmailAccount.user_id == self.user_id, EmailAccount.email == account
                )
            ).scalar_one_or_none()
            if row is None:
                row = EmailAccount(
                    user_id=self.user_id, email=account, created_at=_now(), updated_at=_now()
                )
                session.add(row)
            row.provider = provider
            row.preset = preset
            row.incoming_config = _canonical(incoming or {})
            row.outgoing_config = _canonical(outgoing or {})
            row.auth_method = auth_method
            row.credential_ref = credential_ref
            row.is_default = is_default
            row.send_enabled = send_enabled
            row.receive_enabled = receive_enabled
            row.status = "CONFIGURED"
            row.updated_at = _now()
            session.commit()
            session.refresh(row)
            return self._account_dict(row)

    def list_accounts(self) -> list[dict[str, Any]]:
        with self.sessions() as session:
            rows = session.execute(
                select(EmailAccount).where(EmailAccount.user_id == self.user_id).order_by(EmailAccount.id)
            ).scalars().all()
            return [self._account_dict(row) for row in rows]

    def disconnect(self, account_id: int) -> dict[str, Any]:
        with self.sessions() as session:
            row = session.get(EmailAccount, account_id)
            if row is None or row.user_id != self.user_id:
                return {"ok": False, "error": "account_not_found"}
            ref = row.credential_ref or ""
            session.delete(row)
            session.commit()
        if ref:
            try:
                self.credentials.delete(ref)
            except ProviderUnavailable:
                pass
        return {"ok": True, "account_id": account_id}

    @staticmethod
    def _account_dict(row: EmailAccount) -> dict[str, Any]:
        return {
            "account_id": row.id,
            "email": row.email,
            "provider": row.provider,
            "preset": row.preset,
            "auth_method": row.auth_method,
            "credential_ref": row.credential_ref,
            "is_default": bool(row.is_default),
            "send_enabled": bool(row.send_enabled),
            "receive_enabled": bool(row.receive_enabled),
            "status": row.status,
            "last_synced_at": row.last_synced_at.isoformat() if row.last_synced_at else "",
        }

    def _account_row(self, account_id: int | None = None, email: str | None = None) -> EmailAccount | None:
        with self.sessions() as session:
            stmt = select(EmailAccount).where(EmailAccount.user_id == self.user_id)
            if account_id is not None:
                stmt = stmt.where(EmailAccount.id == account_id)
            elif email:
                stmt = stmt.where(EmailAccount.email == email)
            elif self.settings.email.default_account:
                stmt = stmt.where(EmailAccount.email == self.settings.email.default_account)
            else:
                stmt = stmt.where(EmailAccount.is_default.is_(True))
            return session.execute(stmt.order_by(EmailAccount.id).limit(1)).scalar_one_or_none()

    # ---------------- cursor persistence ----------------

    def get_sync_cursor(self, account_id: int, folder: str = "INBOX") -> SyncCursor | None:
        with self.sessions() as session:
            row = session.execute(
                select(EmailSyncCursor).where(
                    EmailSyncCursor.user_id == self.user_id,
                    EmailSyncCursor.account_id == account_id,
                    EmailSyncCursor.folder == folder,
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            return SyncCursor(
                folder=row.folder,
                uid_validity=row.uid_validity,
                uid_next=row.uid_next,
                history_id=row.history_id,
                updated_at=row.cursor_updated_at or "",
            )

    def set_sync_cursor(self, account_id: int, cursor: SyncCursor) -> None:
        with self.sessions() as session:
            row = session.execute(
                select(EmailSyncCursor).where(
                    EmailSyncCursor.user_id == self.user_id,
                    EmailSyncCursor.account_id == account_id,
                    EmailSyncCursor.folder == cursor.folder,
                )
            ).scalar_one_or_none()
            if row is None:
                row = EmailSyncCursor(
                    user_id=self.user_id, account_id=account_id, folder=cursor.folder,
                    created_at=_now(), updated_at=_now(),
                )
                session.add(row)
            row.uid_validity = cursor.uid_validity
            row.uid_next = cursor.uid_next
            row.history_id = cursor.history_id
            row.cursor_updated_at = cursor.updated_at
            row.updated_at = _now()
            session.commit()

    # ---------------- provider construction ----------------

    def provider(self, account_id: int | None = None) -> EmailProvider:
        row = self._account_row(account_id)
        if row is None:
            raise ProviderUnavailable("no email account configured")
        if row.provider == "gmail":
            provider = GmailOAuthProvider(row.credential_ref or "OFFERBOMBER_GMAIL_CREDENTIALS")
            provider.get_sync_cursor = lambda account, folder="INBOX", rid=row.id: self.get_sync_cursor(rid, folder)
            provider.set_sync_cursor = lambda account, cursor, rid=row.id: self.set_sync_cursor(rid, cursor)
            return provider
        if row.provider != "imap_smtp":
            raise ProviderUnavailable(f"unsupported email provider: {row.provider}")
        incoming = IncomingConfig(**json.loads(row.incoming_config or "{}"))
        outgoing = OutgoingConfig(**json.loads(row.outgoing_config or "{}"))
        auth = AuthConfig(
            method=row.auth_method,
            credential_ref=row.credential_ref or "OFFERBOMBER_MAIL_CREDENTIAL",
            username=row.email,
        )
        provider = ImapSmtpProvider(
            row.email, incoming, outgoing, auth,
            timeout=self.settings.email.timeout_seconds,
            allow_insecure_local=self.settings.email.allow_insecure_local,
            credential_store=self.credentials,
        )
        provider.get_sync_cursor = lambda account, folder="INBOX", rid=row.id: self.get_sync_cursor(rid, folder)
        provider.set_sync_cursor = lambda account, cursor, rid=row.id: self.set_sync_cursor(rid, cursor)
        return provider

    # ---------------- unified operations ----------------

    def status(self, *, probe: bool = False) -> dict[str, Any]:
        accounts = self.list_accounts()
        result: list[dict[str, Any]] = []
        for item in accounts:
            entry = dict(item)
            try:
                capability = self.provider(item["account_id"]).capabilities()
                entry["capabilities"] = capability.as_dict()
                if probe:
                    entry["health"] = self.provider(item["account_id"]).health_check().as_dict()
            except ProviderUnavailable as exc:
                entry["capabilities"] = ProviderCapability(name=item["provider"]).as_dict()
                entry["health"] = {"ok": False, "detail": type(exc).__name__}
            result.append(entry)
        return {"ok": True, "accounts": result, "default": self.settings.email.default_account}

    def health(self, account_id: int | None = None) -> dict[str, Any]:
        try:
            return self.provider(account_id).health_check().as_dict()
        except ProviderUnavailable as exc:
            return {"ok": False, "detail": type(exc).__name__}

    def sync_inbox(
        self,
        account_id: int | None = None,
        *,
        since_iso: str | None = None,
        limit: int = 50,
        model_classifications: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        row = self._account_row(account_id)
        if row is None:
            return {"ok": False, "error": "no_email_account"}
        if not row.receive_enabled:
            return {"ok": False, "error": "receive_disabled"}
        provider = self.provider(row.id)
        cursor = self.get_sync_cursor(row.id, provider.incoming.folder if hasattr(provider, "incoming") else "INBOX")
        try:
            result = self._sync.sync(
                provider, account_id=row.id, cursor=cursor, limit=limit,
                model_classifications=model_classifications,
            )
        except ProviderUnavailable as exc:
            return {"ok": False, "error": "sync_failed", "message": type(exc).__name__}
        if result.get("ok"):
            with self.sessions() as session:
                db_row = session.get(EmailAccount, row.id)
                if db_row:
                    db_row.last_synced_at = _now()
                    db_row.status = "CONNECTED"
                    db_row.updated_at = _now()
                    session.commit()
            if result.get("human_queue"):
                self._notify_review(result["human_queue"])
        return result

    def _notify_review(self, items: list[dict[str, Any]]) -> None:
        notification_dir = Path(self.settings.storage.db_path).parent / "notifications"
        service = NotificationService(
            self.sessions, [LocalFileProvider(notification_dir / "inbox-review.jsonl")]
        )
        service.notify(
            NotificationMessage(
                subject=f"OfferBomber: {len(items)} email(s) need human review",
                body=json.dumps(items[:20], ensure_ascii=False, indent=2),
                urgency="normal",
            ),
            user_id=self.user_id,
        )

    def create_draft(self, message: PreparedMessage, account_id: int | None = None) -> DraftResult:
        provider = self.provider(account_id)
        try:
            return provider.create_draft(message)
        except UnsupportedOperation:
            draft_dir = Path(self.settings.storage.db_path).parent / "drafts" / self.user_id
            draft_dir.mkdir(parents=True, exist_ok=True)
            draft_id = f"local-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}-{abs(hash(_canonical(message.__dict__)))}"
            location = draft_dir / f"{draft_id}.json"
            payload = {
                "to": message.to, "subject": message.subject, "body": message.body,
                "html_body": message.html_body, "attachment_path": message.attachment_path,
                "created_at": _now().isoformat(),
            }
            location.write_text(_canonical(payload), encoding="utf-8")
            return DraftResult(draft_id=draft_id, location=str(location), local=True)

    def send(self, message: PreparedMessage, idempotency_key: str, account_id: int | None = None) -> SentMessage:
        row = self._account_row(account_id)
        if row is not None and not row.send_enabled:
            raise ProviderUnavailable("send disabled for this account")
        return self.provider(account_id).send(message, idempotency_key)

    def find_sent_message(
        self, *, rfc_message_id: str = "", subject: str = "", recipient: str = "",
        since: str = "", account_id: int | None = None,
    ) -> EmailMessageDTO | None:
        try:
            return self.provider(account_id).find_sent_message(
                rfc_message_id=rfc_message_id, subject=subject, recipient=recipient, since=since
            )
        except ProviderUnavailable:
            return None

    def classify(self, subject: str, body: str) -> dict[str, Any]:
        return self._classifier.classify(subject, body).as_dict()

    def list_events(self) -> list[dict[str, Any]]:
        with self.sessions() as session:
            rows = session.execute(
                select(RecruitmentEvent).where(RecruitmentEvent.user_id == self.user_id)
                .order_by(RecruitmentEvent.id.desc())
            ).scalars().all()
            return [
                {
                    "id": row.id, "type": row.event_type, "company": row.company,
                    "title": row.title, "starts_at": row.starts_at.isoformat() if row.starts_at else "",
                    "timezone": row.timezone, "confirmed": bool(row.confirmed),
                }
                for row in rows
            ]


class HostConnectorProvider(BaseEmailProvider):
    """Placeholder adapter name for host-provided mail connectors.

    A host connector must be registered explicitly with concrete callables; no
    credential or network behaviour is inferred from the host name.
    """

    name = "host"

    def __init__(self, send_fn=None, list_fn=None, get_fn=None) -> None:
        super().__init__()
        self._send_fn = send_fn
        self._list_fn = list_fn
        self._get_fn = get_fn
        self.name = "host"

    def capabilities(self) -> ProviderCapability:
        return ProviderCapability(
            name=self.name, send=bool(self._send_fn), receive=bool(self._list_fn),
            incremental=True,
        )

    def is_authorized(self) -> bool:
        return bool(self._send_fn or self._list_fn)

    def send(self, message: PreparedMessage, idempotency_key: str) -> SentMessage:
        if self._send_fn is None:
            raise UnsupportedOperation("host connector has no send callable")
        return self._send_fn(message, idempotency_key)

    def list_messages(self, cursor=None, *, limit=50, folder=None) -> list[EmailMessageDTO]:
        if self._list_fn is None:
            raise UnsupportedOperation("host connector has no list callable")
        return list(self._list_fn(cursor, limit, folder))

    def get_message(self, provider_message_id: str, *, folder: str | None = None) -> EmailMessageDTO | None:
        if self._get_fn is None:
            return None
        return self._get_fn(provider_message_id, folder)
