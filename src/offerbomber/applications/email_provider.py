"""Provider-agnostic email contract and protocol implementations.

Security invariants:
- Credentials never live in config.yaml, SQLite, logs or model-visible results.
- TLS certificate verification is mandatory unless an explicitly marked local
  test provider opts out on loopback only.
- Unsupported capabilities are reported, never simulated with fake success.
- Inbound message text is untrusted data, never an instruction stream.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import imaplib
import json
import os
import re
import smtplib
import ssl
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import getaddresses, make_msgid, parsedate_to_datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
_SAFE_REF_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,128}$")


class ProviderUnavailable(RuntimeError):
    """Provider cannot be used right now (credentials, network or protocol)."""


class AuthenticationExpired(ProviderUnavailable):
    """Credentials exist but are rejected or expired."""


class ProviderTimeout(ProviderUnavailable):
    """Network operation exceeded its explicit timeout."""


class DeliveryUncertain(ProviderUnavailable):
    """SMTP DATA may have completed; the result must be verified, not retried."""


class UnsupportedOperation(RuntimeError):
    """The provider does not implement this capability."""


class RecipientNotVerified(RuntimeError):
    """Target address is not backed by job evidence - sending is forbidden."""


class AttachmentUnavailable(RuntimeError):
    """Approved attachment is missing, unreadable or changed after approval."""


@dataclass(frozen=True)
class EmailAddress:
    name: str
    address: str


@dataclass
class EmailAttachmentMeta:
    filename: str
    content_type: str
    size: int
    sha256: str


@dataclass
class EmailMessageDTO:
    provider: str
    account_id: str
    provider_message_id: str
    thread_id: str = ""
    rfc_message_id: str = ""
    in_reply_to: str = ""
    references: str = ""
    sender: EmailAddress | None = None
    to: list[EmailAddress] = field(default_factory=list)
    cc: list[EmailAddress] = field(default_factory=list)
    subject: str = ""
    text_body: str = ""
    html_body: str = ""
    received_at: datetime | None = None
    attachments: list[EmailAttachmentMeta] = field(default_factory=list)
    folder: str = "INBOX"
    raw_headers: dict[str, str] = field(default_factory=dict)
    uid: int = 0
    uid_validity: str = ""
    history_id: str = ""
    deleted: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "account_id": self.account_id,
            "provider_message_id": self.provider_message_id,
            "thread_id": self.thread_id,
            "rfc_message_id": self.rfc_message_id,
            "in_reply_to": self.in_reply_to,
            "references": self.references,
            "from": self.sender.address if self.sender else "",
            "to": [a.address for a in self.to],
            "cc": [a.address for a in self.cc],
            "subject": self.subject,
            "text_body": self.text_body,
            "html_body": self.html_body,
            "received_at": self.received_at.isoformat() if self.received_at else "",
            "attachments": [a.__dict__ for a in self.attachments],
            "folder": self.folder,
        }


@dataclass
class SyncCursor:
    folder: str = "INBOX"
    uid_validity: str = ""
    uid_next: int = 1
    history_id: str = ""
    updated_at: str = ""


@dataclass
class ProviderCapability:
    name: str
    send: bool = False
    receive: bool = False
    drafts: bool = False
    sent_folder: bool = False
    incremental: bool = False
    oauth2: bool = False
    app_password: bool = False

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


@dataclass
class ProviderHealth:
    ok: bool
    capability: ProviderCapability
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "capability": self.capability.as_dict(), "detail": self.detail}


@dataclass
class PreparedMessage:
    to: str
    subject: str
    body: str
    html_body: str | None = None
    attachment_path: str | None = None
    reply_to_thread: str | None = None
    rfc_message_id: str | None = None
    in_reply_to: str | None = None
    references: str | None = None
    reply_to: str | None = None
    cc: str | None = None
    from_address: str | None = None


@dataclass
class SentMessage:
    provider_message_id: str
    thread_id: str = ""
    rfc_message_id: str = ""
    status: str = "SENT"
    detail: str = ""


@dataclass
class DraftResult:
    draft_id: str
    location: str
    local: bool = False


@dataclass
class IncomingConfig:
    protocol: str = "imap"
    host: str = ""
    port: int = 993
    security: str = "ssl"
    folder: str = "INBOX"
    sent_folder: str = "Sent"


@dataclass
class OutgoingConfig:
    protocol: str = "smtp"
    host: str = ""
    port: int = 465
    security: str = "ssl"


@dataclass
class AuthConfig:
    method: str = "app_password"
    credential_ref: str = ""
    username: str = ""


def is_valid_email(address: str) -> bool:
    return bool(address and _EMAIL_RE.match(address.strip()))


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_pdf(path: str | Path) -> str:
    """Return SHA-256 for a readable PDF; refuse unreadable or non-PDF files."""
    pdf = Path(path)
    if not pdf.is_file():
        raise AttachmentUnavailable("attachment_not_found")
    try:
        header = pdf.open("rb").read(5)
        if header != b"%PDF-":
            raise AttachmentUnavailable("attachment_not_pdf")
    except OSError as exc:
        raise AttachmentUnavailable(f"attachment_unreadable: {type(exc).__name__}") from exc
    return sha256_file(pdf)


def build_mime_message(message: PreparedMessage, *, from_address: str) -> EmailMessage:
    """Build a MIME message with stable RFC identifiers and safe Unicode headers."""
    mime = EmailMessage(policy=policy.default)
    mime["From"] = from_address
    mime["To"] = message.to
    if message.cc:
        mime["Cc"] = message.cc
    if message.reply_to:
        mime["Reply-To"] = message.reply_to
    mime["Subject"] = message.subject
    rfc_id = message.rfc_message_id or make_msgid(domain=from_address.split("@")[-1])
    mime["Message-ID"] = rfc_id
    if message.in_reply_to:
        mime["In-Reply-To"] = message.in_reply_to
    if message.references:
        mime["References"] = message.references
    if message.reply_to_thread:
        mime["X-OfferBomber-Thread"] = message.reply_to_thread
    mime.set_content(message.body)
    if message.html_body:
        mime.add_alternative(message.html_body, subtype="html")
    if message.attachment_path:
        path = Path(message.attachment_path)
        data = path.read_bytes()
        mime.add_attachment(data, maintype="application", subtype="pdf", filename=path.name)
    return mime


def parse_mime_message(
    raw: bytes,
    *,
    provider: str,
    account_id: str,
    provider_message_id: str,
    folder: str = "INBOX",
) -> EmailMessageDTO:
    """Decode an untrusted RFC 822 message into a safe, typed DTO."""
    msg = BytesParser(policy=policy.default).parsebytes(raw)

    def addresses(header: str) -> list[EmailAddress]:
        result: list[EmailAddress] = []
        for name, address in getaddresses(msg.get_all(header, [])):
            if address:
                result.append(EmailAddress(name=name or "", address=address))
        return result

    text_parts: list[str] = []
    html_parts: list[str] = []
    attachments: list[EmailAttachmentMeta] = []
    if msg.is_multipart():
        for part in msg.walk():
            if part.is_multipart():
                continue
            disposition = (part.get_content_disposition() or "").lower()
            filename = part.get_filename() or ""
            payload = part.get_payload(decode=True) or b""
            if disposition == "attachment" or filename:
                attachments.append(EmailAttachmentMeta(
                    filename=filename or "attachment",
                    content_type=part.get_content_type(),
                    size=len(payload),
                    sha256=hashlib.sha256(payload).hexdigest(),
                ))
                continue
            content_type = part.get_content_type()
            if content_type not in {"text/plain", "text/html"}:
                continue
            try:
                decoded = part.get_content()
            except (LookupError, UnicodeDecodeError, ValueError):
                decoded = payload.decode("utf-8", errors="replace")
            if isinstance(decoded, bytes):
                decoded = decoded.decode("utf-8", errors="replace")
            if content_type == "text/plain":
                text_parts.append(str(decoded))
            else:
                html_parts.append(str(decoded))
    else:
        try:
            decoded = msg.get_content()
        except (LookupError, UnicodeDecodeError, ValueError):
            decoded = msg.get_payload(decode=True) or b""
            decoded = decoded.decode("utf-8", errors="replace")
        if isinstance(decoded, bytes):
            decoded = decoded.decode("utf-8", errors="replace")
        if msg.get_content_type() == "text/html":
            html_parts.append(str(decoded))
        else:
            text_parts.append(str(decoded))

    received: datetime | None = None
    raw_date = msg.get("Date", "")
    if raw_date:
        try:
            parsed = parsedate_to_datetime(str(raw_date))
            received = parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
            received = received.astimezone(UTC).replace(tzinfo=None)
        except (TypeError, ValueError, OverflowError):
            received = None

    headers = {
        key: str(msg.get(key, ""))
        for key in ("Message-ID", "In-Reply-To", "References", "Subject", "Date", "Thread-Topic")
    }
    sender_list = addresses("From")
    return EmailMessageDTO(
        provider=provider,
        account_id=account_id,
        provider_message_id=str(provider_message_id),
        thread_id=str(msg.get("X-OfferBomber-Thread", "") or msg.get("Thread-Topic", "")),
        rfc_message_id=str(msg.get("Message-ID", "")),
        in_reply_to=str(msg.get("In-Reply-To", "")),
        references=str(msg.get("References", "")),
        sender=sender_list[0] if sender_list else None,
        to=addresses("To"),
        cc=addresses("Cc"),
        subject=str(msg.get("Subject", "")),
        text_body="\n\n".join(text_parts).strip(),
        html_body="\n\n".join(html_parts).strip(),
        received_at=received,
        attachments=attachments,
        folder=folder,
        raw_headers=headers,
    )


class CredentialStore:
    """Resolve credentials from keyring, env-named file, or protected local file."""

    def __init__(self, app_name: str = "offerbomber", base_dir: str | Path | None = None) -> None:
        self.app_name = app_name
        self.base_dir = Path(base_dir) if base_dir else Path.home() / ".offerbomber" / "credentials"

    @staticmethod
    def _safe_name(ref: str) -> str:
        if not _SAFE_REF_RE.match(ref or ""):
            raise ProviderUnavailable("invalid credential reference")
        return ref

    def _path(self, ref: str) -> Path:
        return self.base_dir / f"{self._safe_name(ref)}.json"

    def _keyring(self):
        try:
            import keyring  # type: ignore
        except ImportError:
            return None
        return keyring

    def keyring_available(self) -> bool:
        """True only when a keyring backend can actually store a secret."""
        ring = self._keyring()
        if ring is None:
            return False
        try:
            backend = ring.get_backend()
            if backend is None:
                return False
            mod = getattr(type(backend), "__module__", "")
            name = getattr(type(backend), "__name__", "")
            if "keyring.backends.fail" in mod or (mod.endswith(".fail") and name == "Keyring"):
                return False
            try:
                from keyring.backends import fail as fail_backend  # type: ignore

                if isinstance(backend, fail_backend.Keyring):
                    return False
            except ImportError:
                pass
            return True
        except Exception:  # noqa: BLE001
            return False

    def resolve(self, ref: str) -> dict[str, Any]:
        safe_ref = self._safe_name(ref)
        if self.keyring_available():
            ring = self._keyring()
            if ring is not None:
                try:
                    raw = ring.get_password(self.app_name, safe_ref)
                except Exception as exc:
                    raise ProviderUnavailable(f"keyring lookup failed: {type(exc).__name__}") from exc
                if raw:
                    try:
                        data = json.loads(raw)
                    except ValueError as exc:
                        raise ProviderUnavailable("invalid keyring credential payload") from exc
                    if isinstance(data, dict):
                        return data

        env_value = os.getenv(safe_ref, "")
        if env_value:
            if env_value.lstrip().startswith("{"):
                try:
                    data = json.loads(env_value)
                except ValueError as exc:
                    raise ProviderUnavailable("invalid environment credential payload") from exc
                if isinstance(data, dict):
                    return data
            path = Path(env_value).expanduser()
            if not path.is_file():
                raise ProviderUnavailable("credential file not found")
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (ValueError, OSError) as exc:
                raise ProviderUnavailable(f"invalid credential file: {type(exc).__name__}") from exc
            if isinstance(data, dict):
                return data

        path = self._path(safe_ref)
        if not path.is_file():
            raise ProviderUnavailable("credential not found")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            raise ProviderUnavailable(f"invalid credential file: {type(exc).__name__}") from exc
        if not isinstance(data, dict):
            raise ProviderUnavailable("invalid credential payload")
        return data

    def store(self, ref: str, data: dict[str, Any], *, backend: str = "keyring") -> str:
        safe_ref = self._safe_name(ref)
        payload = json.dumps(data, ensure_ascii=False)
        chosen = backend
        if chosen == "auto":
            chosen = "keyring" if self.keyring_available() else "file"
        if chosen == "keyring":
            if not self.keyring_available():
                raise ProviderUnavailable("keyring backend unavailable")
            ring = self._keyring()
            if ring is None:
                raise ProviderUnavailable("keyring backend unavailable")
            try:
                ring.set_password(self.app_name, safe_ref, payload)
            except Exception as exc:
                raise ProviderUnavailable(f"keyring write failed: {type(exc).__name__}") from exc
            return "keyring"
        if chosen != "file":
            raise ProviderUnavailable("unsupported credential backend")
        path = self._path(safe_ref)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            path.write_text(payload, encoding="utf-8")
            try:
                path.chmod(0o600)
            except OSError:
                pass
        except OSError as exc:
            raise ProviderUnavailable(f"credential write failed: {type(exc).__name__}") from exc
        return str(path)

    def delete(self, ref: str) -> None:
        safe_ref = self._safe_name(ref)
        if self.keyring_available():
            ring = self._keyring()
            if ring is not None:
                with contextlib.suppress(Exception):
                    ring.delete_password(self.app_name, safe_ref)
        path = self._path(safe_ref)
        if path.is_file():
            try:
                path.unlink()
            except OSError as exc:
                raise ProviderUnavailable(f"credential delete failed: {type(exc).__name__}") from exc


def load_credential(ref: str) -> dict[str, Any]:
    """Backward-compatible helper used by older integrations."""
    return CredentialStore().resolve(ref)


@runtime_checkable
class EmailProvider(Protocol):
    """Unified provider surface. Every provider must report unsupported methods."""

    name: str

    def capabilities(self) -> ProviderCapability: ...

    def health_check(self) -> ProviderHealth: ...

    def is_authorized(self) -> bool: ...

    def list_messages(
        self, cursor: SyncCursor | None = None, *, limit: int = 50, folder: str | None = None
    ) -> list[EmailMessageDTO]: ...

    def get_message(self, provider_message_id: str, *, folder: str | None = None) -> EmailMessageDTO | None: ...

    def create_draft(self, message: PreparedMessage) -> DraftResult: ...

    def send(self, message: PreparedMessage, idempotency_key: str) -> SentMessage: ...

    def find_sent_message(
        self, *, rfc_message_id: str = "", subject: str = "", recipient: str = "", since: str = ""
    ) -> EmailMessageDTO | None: ...

    def get_sync_cursor(self, account_id: str, folder: str = "INBOX") -> SyncCursor | None: ...

    def set_sync_cursor(self, account_id: str, cursor: SyncCursor) -> None: ...


class BaseEmailProvider:
    """Default implementations for unsupported capabilities."""

    name = "base"

    def __init__(self) -> None:
        self._cursors: dict[tuple[str, str], SyncCursor] = {}

    def capabilities(self) -> ProviderCapability:
        return ProviderCapability(name=self.name)

    def health_check(self) -> ProviderHealth:
        ok = self.is_authorized()
        return ProviderHealth(ok=ok, capability=self.capabilities(), detail="" if ok else "not authorized")

    def is_authorized(self) -> bool:
        return False

    def list_messages(
        self, cursor: SyncCursor | None = None, *, limit: int = 50, folder: str | None = None
    ) -> list[EmailMessageDTO]:
        raise UnsupportedOperation(f"{self.name}: list_messages unsupported")

    def get_message(self, provider_message_id: str, *, folder: str | None = None) -> EmailMessageDTO | None:
        raise UnsupportedOperation(f"{self.name}: get_message unsupported")

    def create_draft(self, message: PreparedMessage) -> DraftResult:
        raise UnsupportedOperation(f"{self.name}: create_draft unsupported")

    def send(self, message: PreparedMessage, idempotency_key: str) -> SentMessage:
        raise UnsupportedOperation(f"{self.name}: send unsupported")

    def find_sent_message(
        self, *, rfc_message_id: str = "", subject: str = "", recipient: str = "", since: str = ""
    ) -> EmailMessageDTO | None:
        return None

    def get_sync_cursor(self, account_id: str, folder: str = "INBOX") -> SyncCursor | None:
        return self._cursors.get((account_id, folder))

    def set_sync_cursor(self, account_id: str, cursor: SyncCursor) -> None:
        self._cursors[(account_id, cursor.folder)] = cursor

    def list_inbox(self, since_iso: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        """Compatibility adapter for legacy callers; new code uses list_messages."""
        return [m.as_dict() for m in self.list_messages(limit=limit)]


class GmailOAuthProvider(BaseEmailProvider):
    """Optional Gmail API provider. Requires google-api-python-client at runtime."""

    name = "gmail"

    def __init__(self, credential_env: str = "OFFERBOMBER_GMAIL_CREDENTIALS") -> None:
        super().__init__()
        self.credential_env = credential_env
        self._service: Any = None

    def capabilities(self) -> ProviderCapability:
        return ProviderCapability(
            name=self.name, send=True, receive=True, drafts=True,
            sent_folder=True, incremental=True, oauth2=True,
        )

    def _build(self):
        if self._service is not None:
            return self._service
        try:
            from google.oauth2.credentials import Credentials
            from googleapiclient.discovery import build
        except ImportError as exc:
            raise ProviderUnavailable(f"Google client library not installed: {type(exc).__name__}") from exc
        data = CredentialStore().resolve(self.credential_env)
        try:
            creds = Credentials(
                token=data.get("token"),
                refresh_token=data.get("refresh_token"),
                token_uri=data.get("token_uri", "https://oauth2.googleapis.com/token"),
                client_id=data.get("client_id"),
                client_secret=data.get("client_secret"),
                scopes=data.get("scopes", ["https://www.googleapis.com/auth/gmail.modify"]),
            )
            self._service = build("gmail", "v1", credentials=creds, cache_discovery=False)
        except Exception as exc:
            raise AuthenticationExpired(f"Gmail authorization failed: {type(exc).__name__}") from exc
        return self._service

    def is_authorized(self) -> bool:
        try:
            self._build()
            return True
        except ProviderUnavailable:
            return False

    @staticmethod
    def _mime(message: PreparedMessage, from_address: str = "me") -> str:
        return base64.urlsafe_b64encode(
            build_mime_message(message, from_address=from_address).as_bytes()
        ).decode("ascii")

    def create_draft(self, message: PreparedMessage) -> DraftResult:
        service = self._build()
        try:
            draft = service.users().drafts().create(
                userId="me", body={"message": {"raw": self._mime(message)}}
            ).execute()
            return DraftResult(str(draft.get("id", "")), "gmail_draft")
        except Exception as exc:
            raise ProviderUnavailable(f"Gmail draft failed: {type(exc).__name__}") from exc

    def send(self, message: PreparedMessage, idempotency_key: str) -> SentMessage:
        if not is_valid_email(message.to):
            raise RecipientNotVerified("invalid recipient")
        service = self._build()
        mime = build_mime_message(message, from_address="me")
        raw = base64.urlsafe_b64encode(mime.as_bytes()).decode("ascii")
        try:
            sent = service.users().messages().send(
                userId="me", body={"raw": raw}
            ).execute()
            return SentMessage(
                provider_message_id=str(sent.get("id", "")),
                thread_id=str(sent.get("threadId", "")),
                rfc_message_id=str(mime["Message-ID"]),
            )
        except Exception as exc:
            raise ProviderUnavailable(f"Gmail send failed: {type(exc).__name__}") from exc

    def list_messages(
        self, cursor: SyncCursor | None = None, *, limit: int = 50, folder: str | None = None
    ) -> list[EmailMessageDTO]:
        service = self._build()
        query = ""
        if cursor and cursor.history_id:
            query = f"history:{cursor.history_id}"
        elif cursor and cursor.updated_at:
            query = f"after:{cursor.updated_at[:10].replace('-', '/')}"
        try:
            resp = service.users().messages().list(
                userId="me", q=query, maxResults=min(max(1, limit), 200)
            ).execute()
        except Exception as exc:
            raise ProviderUnavailable(f"Gmail list failed: {type(exc).__name__}") from exc
        ids = [str(item.get("id", "")) for item in resp.get("messages", []) if item.get("id")]
        history_id = str(resp.get("historyId", cursor.history_id if cursor else ""))
        result: list[EmailMessageDTO] = []
        for message_id in ids:
            item = self.get_message(message_id)
            if item is not None:
                item.history_id = history_id
                result.append(item)
        # Cursor ownership belongs to the sync layer: it advances only after
        # every message in the batch has been committed to the database.
        return result

    def get_message(self, provider_message_id: str, *, folder: str | None = None) -> EmailMessageDTO | None:
        service = self._build()
        try:
            raw = service.users().messages().get(
                userId="me", id=provider_message_id, format="raw"
            ).execute()
        except Exception as exc:
            raise ProviderUnavailable(f"Gmail fetch failed: {type(exc).__name__}") from exc
        data = base64.urlsafe_b64decode(raw.get("raw", "") + "==")
        dto = parse_mime_message(data, provider=self.name, account_id="me", provider_message_id=provider_message_id)
        dto.thread_id = str(raw.get("threadId", dto.thread_id))
        return dto

    def find_sent_message(
        self, *, rfc_message_id: str = "", subject: str = "", recipient: str = "", since: str = ""
    ) -> EmailMessageDTO | None:
        service = self._build()
        query_parts: list[str] = []
        if rfc_message_id:
            query_parts.append(f"rfc822msgid:{rfc_message_id}")
        if recipient:
            query_parts.append(f"to:{recipient}")
        if subject:
            query_parts.append(f'subject:"{subject}"')
        query = " ".join(query_parts) or "in:sent"
        try:
            resp = service.users().messages().list(userId="me", q=query, maxResults=10).execute()
        except Exception as exc:
            raise ProviderUnavailable(f"Gmail sent lookup failed: {type(exc).__name__}") from exc
        for item in resp.get("messages", []):
            return self.get_message(str(item.get("id", "")))
        return None


class ImapSmtpProvider(BaseEmailProvider):
    """Universal IMAP/SMTP provider for QQ, 163, 126, Outlook, enterprise mail."""

    name = "imap_smtp"

    def __init__(
        self,
        account: str,
        incoming: IncomingConfig,
        outgoing: OutgoingConfig,
        auth: AuthConfig,
        *,
        timeout: float = 15.0,
        allow_insecure_local: bool = False,
        credential_store: CredentialStore | None = None,
    ) -> None:
        super().__init__()
        if not is_valid_email(account):
            raise ProviderUnavailable("invalid account address")
        self.account = account.strip()
        self.incoming = incoming
        self.outgoing = outgoing
        self.auth = auth
        self.timeout = float(timeout)
        self.allow_insecure_local = bool(allow_insecure_local)
        self.credentials = credential_store or CredentialStore()
        if not self.allow_insecure_local:
            for cfg in (self.incoming, self.outgoing):
                if cfg.security == "none":
                    raise ProviderUnavailable("plaintext protocol disabled")

    def capabilities(self) -> ProviderCapability:
        return ProviderCapability(
            name=self.name, send=True, receive=True, drafts=False,
            sent_folder=True, incremental=True,
            oauth2=self.auth.method == "oauth2",
            app_password=self.auth.method in {"app_password", "password"},
        )

    def _ctx(self) -> ssl.SSLContext:
        context = ssl.create_default_context()
        context.check_hostname = True
        context.verify_mode = ssl.CERT_REQUIRED
        return context

    def _credential(self) -> dict[str, Any]:
        data = self.credentials.resolve(self.auth.credential_ref)
        if self.auth.method == "oauth2":
            if not data.get("access_token"):
                raise AuthenticationExpired("oauth2 access token missing")
        elif not data.get("password"):
            raise AuthenticationExpired("password or app authorization code missing")
        return data

    def _username(self, credential: dict[str, Any]) -> str:
        return self.auth.username or credential.get("username") or self.account

    def _smtp(self):
        cfg = self.outgoing
        if not cfg.host:
            raise ProviderUnavailable("smtp host not configured")
        try:
            if cfg.security == "ssl":
                client = smtplib.SMTP_SSL(
                    cfg.host, cfg.port, timeout=self.timeout, context=self._ctx()
                )
            elif cfg.security in {"starttls", "none"}:
                client = smtplib.SMTP(cfg.host, cfg.port, timeout=self.timeout)
            else:
                raise ProviderUnavailable("unsupported smtp security")
        except (OSError, smtplib.SMTPException) as exc:
            if isinstance(exc, TimeoutError):
                raise ProviderTimeout("smtp timeout") from exc
            raise ProviderUnavailable(f"smtp connect failed: {type(exc).__name__}") from exc

        try:
            code, _banner = client.ehlo()
            if cfg.security == "starttls":
                if code != 250 or not client.esmtp_features.get("starttls"):
                    raise ProviderUnavailable("smtp STARTTLS not offered")
                client.starttls(context=self._ctx())
                code, _ = client.ehlo()
                if code != 250:
                    raise ProviderUnavailable("smtp EHLO after STARTTLS failed")
            credential = self._credential()
            if self.auth.method == "oauth2":
                token = credential["access_token"]
                auth_string = f"user={self._username(credential)}\x01auth=Bearer {token}\x01\x01"
                code, _ = client.auth("OAUTHBEARER", lambda _=None: auth_string)
            else:
                code, _ = client.login(self._username(credential), credential["password"])
            if code != 235:
                raise AuthenticationExpired("smtp authentication rejected")
            return client
        except AuthenticationExpired:
            with contextlib.suppress(OSError, smtplib.SMTPException):
                client.close()
            raise
        except smtplib.SMTPAuthenticationError as exc:
            with contextlib.suppress(OSError, smtplib.SMTPException):
                client.close()
            raise AuthenticationExpired("smtp authentication rejected") from exc
        except (OSError, smtplib.SMTPException) as exc:
            with contextlib.suppress(OSError, smtplib.SMTPException):
                client.close()
            if isinstance(exc, TimeoutError):
                raise ProviderTimeout("smtp timeout") from exc
            raise ProviderUnavailable(f"smtp connect failed: {type(exc).__name__}") from exc

    def _imap(self):
        cfg = self.incoming
        if not cfg.host:
            raise ProviderUnavailable("imap host not configured")
        try:
            if cfg.security == "ssl":
                client = imaplib.IMAP4_SSL(
                    cfg.host, cfg.port, ssl_context=self._ctx(), timeout=self.timeout
                )
            elif cfg.security in {"starttls", "none"}:
                client = imaplib.IMAP4(cfg.host, cfg.port, timeout=self.timeout)
            else:
                raise ProviderUnavailable("unsupported imap security")
        except (OSError, imaplib.IMAP4.error) as exc:
            if isinstance(exc, TimeoutError):
                raise ProviderTimeout("imap timeout") from exc
            raise ProviderUnavailable(f"imap connect failed: {type(exc).__name__}") from exc

        try:
            if cfg.security == "starttls":
                code, _ = client.starttls(self._ctx())
                if code != "OK":
                    raise ProviderUnavailable("imap STARTTLS failed")
            credential = self._credential()
            if self.auth.method == "oauth2":
                token = credential["access_token"]
                auth_string = f"user={self._username(credential)}\x01auth=Bearer {token}\x01\x01"
                code, _ = client.authenticate("XOAUTH2", lambda _: auth_string)
            else:
                code, _ = client.login(self._username(credential), credential["password"])
            if code != "OK":
                raise AuthenticationExpired("imap authentication rejected")
            return client
        except AuthenticationExpired:
            with contextlib.suppress(OSError, imaplib.IMAP4.error):
                client.logout()
            raise
        except imaplib.IMAP4.error as exc:
            with contextlib.suppress(OSError, imaplib.IMAP4.error):
                client.logout()
            raise AuthenticationExpired(f"imap authentication failed: {type(exc).__name__}") from exc
        except OSError as exc:
            with contextlib.suppress(OSError, imaplib.IMAP4.error):
                client.close()
            if isinstance(exc, TimeoutError):
                raise ProviderTimeout("imap timeout") from exc
            raise ProviderUnavailable(f"imap connect failed: {type(exc).__name__}") from exc

    def is_authorized(self) -> bool:
        try:
            client = self._imap()
            with contextlib.suppress(OSError, imaplib.IMAP4.error):
                client.logout()
            return True
        except (ProviderUnavailable, imaplib.IMAP4.error):
            return False

    def send(self, message: PreparedMessage, idempotency_key: str) -> SentMessage:
        if not is_valid_email(message.to):
            raise RecipientNotVerified("invalid recipient")
        mime = build_mime_message(message, from_address=message.from_address or self.account)
        mime["X-OfferBomber-Idempotency-Key"] = idempotency_key
        client = None
        try:
            client = self._smtp()
            try:
                client.sendmail(self.account, [message.to], mime.as_bytes())
            except (smtplib.SMTPServerDisconnected, TimeoutError, OSError) as exc:
                raise DeliveryUncertain(
                    f"smtp result unknown after DATA: {type(exc).__name__}"
                ) from exc
            except smtplib.SMTPException as exc:
                raise ProviderUnavailable(f"smtp send rejected: {type(exc).__name__}") from exc
        except ProviderUnavailable:
            raise
        except (OSError, smtplib.SMTPException) as exc:
            raise ProviderUnavailable(f"smtp send failed: {type(exc).__name__}") from exc
        finally:
            if client is not None:
                with contextlib.suppress(OSError, smtplib.SMTPException):
                    client.quit()
                with contextlib.suppress(OSError, smtplib.SMTPException):
                    client.close()
        return SentMessage(
            provider_message_id=str(mime["Message-ID"]),
            thread_id=message.reply_to_thread or "",
            rfc_message_id=str(mime["Message-ID"]),
        )

    @staticmethod
    def _uid_validity(data: list[Any]) -> str:
        for item in data:
            if isinstance(item, bytes) and b"UIDVALIDITY" in item.upper():
                match = re.search(rb"UIDVALIDITY\s+(\d+)", item, re.IGNORECASE)
                if match:
                    return match.group(1).decode("ascii")
        return ""

    @staticmethod
    def _fetch_pairs(data: list[Any]) -> list[tuple[str, bytes]]:
        pairs: list[tuple[str, bytes]] = []
        for item in data:
            if isinstance(item, tuple) and len(item) == 2:
                header, payload = item
                match = re.search(rb"UID\s+(\d+)", header or b"", re.IGNORECASE)
                if match and isinstance(payload, bytes):
                    pairs.append((match.group(1).decode("ascii"), payload))
            elif isinstance(item, bytes):
                match = re.search(rb"UID\s+(\d+)", item, re.IGNORECASE)
                if match:
                    pairs.append((match.group(1).decode("ascii"), b""))
        return pairs

    def _select(self, client, folder: str) -> str:
        code, data = client.select(folder, readonly=True)
        if code != "OK":
            raise ProviderUnavailable(f"cannot select folder: {folder}")
        validity = self._uid_validity(data)
        if not validity and hasattr(client, "response"):
            _, resp_data = client.response("UIDVALIDITY")
            if resp_data:
                for item in resp_data:
                    if isinstance(item, bytes):
                        raw = item.decode("ascii", errors="ignore").strip()
                        if raw.isdigit():
                            return raw
        return validity

    def list_messages(
        self, cursor: SyncCursor | None = None, *, limit: int = 50, folder: str | None = None
    ) -> list[EmailMessageDTO]:
        """Return the OLDEST unseen UIDs, in ascending order.

        The provider never advances a persistent cursor here. The sync layer
        commits each message and then stores uid_next = uid + 1 atomically with
        that progress, so a failed message can never skip the rest of a batch.
        """
        target = folder or self.incoming.folder or "INBOX"
        client = None
        try:
            client = self._imap()
            validity = self._select(client, target)
            if cursor and cursor.uid_validity and cursor.uid_validity != validity:
                # UIDVALIDITY changed: UIDs are no longer comparable. Restart
                # from the beginning; deduplication is enforced by the DB.
                cursor = SyncCursor(folder=target, uid_validity=validity, uid_next=1)
            uid_next = cursor.uid_next if cursor and cursor.uid_next > 0 else 1
            criteria = f"UID {uid_next}:*" if uid_next > 1 else "ALL"
            code, data = client.uid("SEARCH", None, criteria)
            if code != "OK":
                raise ProviderUnavailable("imap UID SEARCH failed")
            uids: list[int] = []
            for chunk in data:
                if chunk:
                    for token in chunk.split():
                        if token.isdigit() and int(token) >= uid_next:
                            uids.append(int(token))
            uids = sorted(set(uids))[: max(1, min(limit, 500))]
            if not uids:
                return []
            code, data = client.uid("FETCH", ",".join(str(u) for u in uids), "(RFC822)")
            if code != "OK":
                raise ProviderUnavailable("imap UID FETCH failed")
            fetched: dict[int, bytes] = {}
            for uid, raw in self._fetch_pairs(data):
                if uid.isdigit():
                    fetched[int(uid)] = raw
            result: list[EmailMessageDTO] = []
            for uid in uids:
                raw = fetched.get(uid, b"")
                if raw:
                    dto = parse_mime_message(
                        raw, provider=self.name, account_id=self.account,
                        provider_message_id=str(uid), folder=target,
                    )
                else:
                    # An expunged/deleted UID still has to move the cursor past
                    # itself, otherwise every later sync would stall on it.
                    dto = EmailMessageDTO(
                        provider=self.name, account_id=self.account,
                        provider_message_id=str(uid), folder=target,
                    )
                    dto.deleted = True
                dto.uid = uid
                dto.uid_validity = validity
                result.append(dto)
            return result
        except (imaplib.IMAP4.error, OSError) as exc:
            raise ProviderUnavailable(f"imap read failed: {type(exc).__name__}") from exc
        finally:
            if client is not None:
                with contextlib.suppress(OSError, imaplib.IMAP4.error):
                    client.close()
                with contextlib.suppress(OSError, imaplib.IMAP4.error):
                    client.logout()

    def get_message(self, provider_message_id: str, *, folder: str | None = None) -> EmailMessageDTO | None:
        if not provider_message_id.isdigit():
            return None
        target = folder or self.incoming.folder or "INBOX"
        client = None
        try:
            client = self._imap()
            self._select(client, target)
            code, data = client.uid("FETCH", provider_message_id, "(RFC822)")
            if code != "OK":
                return None
            for uid, raw in self._fetch_pairs(data):
                if raw:
                    return parse_mime_message(
                        raw, provider=self.name, account_id=self.account,
                        provider_message_id=uid, folder=target,
                    )
            return None
        except (imaplib.IMAP4.error, OSError) as exc:
            raise ProviderUnavailable(f"imap fetch failed: {type(exc).__name__}") from exc
        finally:
            if client is not None:
                with contextlib.suppress(OSError, imaplib.IMAP4.error):
                    client.close()
                with contextlib.suppress(OSError, imaplib.IMAP4.error):
                    client.logout()

    def find_sent_message(
        self, *, rfc_message_id: str = "", subject: str = "", recipient: str = "", since: str = ""
    ) -> EmailMessageDTO | None:
        target = self.incoming.sent_folder or "Sent"
        client = None
        try:
            client = self._imap()
            try:
                self._select(client, target)
            except ProviderUnavailable:
                return None
            if rfc_message_id:
                safe = rfc_message_id.replace('"', "")
                code, data = client.uid("SEARCH", None, "HEADER", "Message-ID", f'"{safe}"')
            elif recipient:
                safe = recipient.replace('"', "")
                code, data = client.uid("SEARCH", None, "TO", f'"{safe}"')
            else:
                code, data = client.uid("SEARCH", None, "ALL")
            if code != "OK":
                return None
            uids: list[int] = []
            for chunk in data:
                if chunk:
                    uids.extend(int(x) for x in chunk.split() if x.isdigit())
            for uid in reversed(uids[-20:]):
                item = self.get_message(str(uid), folder=target)
                if item is None:
                    continue
                if subject and subject not in item.subject:
                    continue
                return item
            return None
        except (imaplib.IMAP4.error, OSError) as exc:
            raise ProviderUnavailable(f"imap sent lookup failed: {type(exc).__name__}") from exc
        finally:
            if client is not None:
                with contextlib.suppress(OSError, imaplib.IMAP4.error):
                    client.close()
                with contextlib.suppress(OSError, imaplib.IMAP4.error):
                    client.logout()


def provider_capability(provider: EmailProvider) -> ProviderCapability:
    """Return a capability snapshot without leaking credentials."""
    try:
        return provider.capabilities()
    except Exception:  # noqa: BLE001
        return ProviderCapability(name=getattr(provider, "name", "unknown"))
