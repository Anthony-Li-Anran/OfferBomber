"""Loopback-only SMTP/IMAP integration for the Phase 4.1 mail loop.

No real mailbox, credential or external network is used. The plaintext protocol
is enabled only because both servers bind to 127.0.0.1 and the provider requires
an explicit allow_insecure_local flag.
"""

from __future__ import annotations

import socketserver
import threading
from datetime import datetime, timezone
from email.message import EmailMessage as StdEmailMessage
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from offerbomber.applications.email_provider import CredentialStore
from offerbomber.applications.email_service import EmailService
from offerbomber.applications.pipeline import PreparedMessage
from offerbomber.reporting.daily import DailyReport
from offerbomber.storage.base import Base, make_engine
from offerbomber.storage.fts import ensure_fts5
from offerbomber.storage.models import Application, EmailMessage, Job, RecruitmentEvent

ROOT = Path(__file__).resolve().parents[1]


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class _SmtpHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        self.wfile.write(b"220 127.0.0.1 ESMTP OfferBomber loopback\r\n")
        while True:
            line = self.rfile.readline()
            if not line:
                return
            command = line.decode("utf-8", errors="replace").strip().upper()
            if command.startswith("EHLO") or command.startswith("HELO"):
                self.wfile.write(b"250-127.0.0.1\r\n250-AUTH PLAIN LOGIN\r\n250 OK\r\n")
            elif command.startswith("AUTH"):
                self.wfile.write(b"235 2.7.0 authenticated\r\n")
            elif command.startswith("MAIL FROM") or command.startswith("RCPT TO"):
                self.wfile.write(b"250 OK\r\n")
            elif command == "DATA":
                self.wfile.write(b"354 End with <CRLF>.<CRLF>\r\n")
                chunks: list[bytes] = []
                while True:
                    raw = self.rfile.readline()
                    if not raw or raw in (b".\r\n", b".\n"):
                        break
                    chunks.append(raw)
                self.server.messages.append(b"".join(chunks))  # type: ignore[attr-defined]
                self.wfile.write(b"250 OK queued\r\n")
            elif command == "QUIT":
                self.wfile.write(b"221 Bye\r\n")
                return
            else:
                self.wfile.write(b"250 OK\r\n")


class _LoopbackSmtpServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address):
        self.messages: list[bytes] = []
        super().__init__(address, _SmtpHandler)


class _ImapHandler(socketserver.StreamRequestHandler):
    def _ok(self, tag: str, detail: str = "OK") -> None:
        self.wfile.write(f"{tag} OK {detail}\r\n".encode())

    def _selected_uids(self, folder: str) -> list[int]:
        return [uid for uid, _ in self.server.mailboxes.get(folder, [])]  # type: ignore[attr-defined]

    def _fetch(self, tag: str, uid_list: str, folder: str) -> None:
        mailbox = self.server.mailboxes.get(folder, [])  # type: ignore[attr-defined]
        for raw_uid in uid_list.split(","):
            if not raw_uid.strip().isdigit():
                continue
            uid = int(raw_uid)
            for stored_uid, raw in mailbox:
                if stored_uid != uid:
                    continue
                prefix = f"* {uid} FETCH (UID {uid} RFC822 {{{len(raw)}}}\r\n".encode()
                self.wfile.write(prefix + raw + b")\r\n")
        self._ok(tag, "FETCH completed")

    def handle(self) -> None:
        self.wfile.write(b"* OK IMAP4rev1 OfferBomber loopback ready\r\n")
        folder = "INBOX"
        while True:
            line = self.rfile.readline()
            if not line:
                return
            parts = line.decode("utf-8", errors="replace").strip().split()
            if len(parts) < 2:
                continue
            tag, command = parts[0], parts[1].upper()
            if command == "CAPABILITY":
                self.wfile.write(b"* CAPABILITY IMAP4rev1 UIDPLUS AUTH=PLAIN\r\n")
                self._ok(tag, "CAPABILITY completed")
            elif command == "LOGIN":
                self._ok(tag, "LOGIN completed")
            elif command in {"SELECT", "EXAMINE"}:
                folder = parts[2].strip('"') if len(parts) > 2 else "INBOX"
                uids = self._selected_uids(folder)
                self.wfile.write(f"* {len(uids)} EXISTS\r\n".encode())
                self.wfile.write(b"* OK [UIDVALIDITY 41] UIDs valid\r\n")
                self.wfile.write(f"* OK [UIDNEXT {max(uids) + 1 if uids else 1}] Predicted next UID\r\n".encode())
                self._ok(tag, f"{command} completed")
            elif command == "UID" and len(parts) >= 3:
                action = parts[2].upper()
                if action == "SEARCH":
                    uids = self._selected_uids(folder)
                    if len(parts) >= 4 and parts[3].upper() == "UID" and len(parts) >= 5:
                        boundary = parts[4].split(":")[0]
                        if boundary.isdigit():
                            uids = [u for u in uids if u >= int(boundary)]
                    elif len(parts) >= 5 and parts[3].upper() == "HEADER":
                        needle = " ".join(parts[5:]).strip('"').lower()
                        mailbox = self.server.mailboxes.get(folder, [])  # type: ignore[attr-defined]
                        uids = []
                        for uid, raw in mailbox:
                            if needle in raw.decode("utf-8", errors="replace").lower():
                                uids.append(uid)
                    if uids:
                        self.wfile.write(("* SEARCH " + " ".join(str(u) for u in uids) + "\r\n").encode())
                    else:
                        self.wfile.write(b"* SEARCH\r\n")
                    self._ok(tag, "SEARCH completed")
                elif action == "FETCH" and len(parts) >= 4:
                    self._fetch(tag, parts[3], folder)
                else:
                    self._ok(tag)
            elif command in {"CLOSE", "NOOP", "CHECK", "LOGOUT"}:
                self._ok(tag, f"{command} completed")
                if command == "LOGOUT":
                    return
            else:
                self._ok(tag)


class _LoopbackImapServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address):
        self.mailboxes: dict[str, list[tuple[int, bytes]]] = {"INBOX": [], "Sent": []}
        super().__init__(address, _ImapHandler)


@pytest.fixture()
def loopback_mail(tmp_path):
    smtp = _LoopbackSmtpServer(("127.0.0.1", 0))
    imap = _LoopbackImapServer(("127.0.0.1", 0))
    threads = [
        threading.Thread(target=server.serve_forever, daemon=True) for server in (smtp, imap)
    ]
    for thread in threads:
        thread.start()
    try:
        yield smtp, imap, tmp_path
    finally:
        for server in (smtp, imap):
            server.shutdown()
            server.server_close()
        for thread in threads:
            thread.join(timeout=3)


@pytest.fixture()
def db(tmp_path):
    engine = make_engine(tmp_path / "loopback.db")
    Base.metadata.create_all(engine)
    ensure_fts5(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    yield factory, tmp_path
    engine.dispose()


def _service(factory, tmp_path, imap, smtp):
    from offerbomber.config import load_settings

    settings = load_settings(ROOT / "config.example.yaml")
    settings.storage.db_path = str(tmp_path / "loopback.db")
    settings.email.allow_insecure_local = True
    settings.email.default_account = "applicant@example.com"
    service = EmailService(factory, settings)
    service.credentials = CredentialStore(base_dir=tmp_path / "credentials")
    service.credentials.store(
        "TEST_LOOPBACK_MAIL",
        {"username": "applicant@example.com", "password": "loopback-only-secret"},
        backend="file",
    )
    account = service.add_account(
        "applicant@example.com", preset="custom",
        incoming={
            "protocol": "imap", "host": "127.0.0.1", "port": imap.server_address[1],
            "security": "none", "folder": "INBOX", "sent_folder": "Sent",
        },
        outgoing={
            "protocol": "smtp", "host": "127.0.0.1", "port": smtp.server_address[1],
            "security": "none",
        },
        auth_method="app_password", credential_ref="TEST_LOOPBACK_MAIL", is_default=True,
    )
    return service, account


def _reply_raw(rfc_message_id: str, subject: str, body: str) -> bytes:
    mime = StdEmailMessage()
    mime["From"] = "HR <hr@acme.com>"
    mime["To"] = "applicant@example.com"
    mime["Subject"] = subject
    mime["Message-ID"] = "<reply-1@acme.com>"
    mime["In-Reply-To"] = rfc_message_id
    mime["References"] = rfc_message_id
    mime.set_content(body)
    return mime.as_bytes()


def test_local_smtp_imap_sync_classification_and_report(loopback_mail, db):
    smtp, imap, tmp_path = loopback_mail
    factory, _ = db
    service, account = _service(factory, tmp_path, imap, smtp)

    sent = service.send(
        PreparedMessage(
            to="hr@acme.com", subject="应聘数据分析师",
            body="您好，我对这个岗位很感兴趣。",
        ),
        "loopback-idempotency-1",
    )
    assert sent.rfc_message_id and len(smtp.messages) == 1
    raw_sent = smtp.messages[0]
    assert b"X-OfferBomber-Idempotency-Key: loopback-idempotency-1" in raw_sent
    assert sent.rfc_message_id.encode() in raw_sent

    with factory() as session:
        job = Job(
            external_id="loopback:acme:data-analyst", company="Acme",
            normalized_company="acme", title="Data Analyst",
            normalized_title="data analyst", description="Analyze product metrics",
            source_platform="greenhouse", discovered_at=_now(),
            created_at=_now(), updated_at=_now(), fingerprint="loopback-job",
            recruitment_email="hr@acme.com",
        )
        session.add(job)
        session.flush()
        app = Application(
            user_id="default", job_id=job.id, status="SUBMITTED",
            channel="EMAIL", recipient="hr@acme.com", created_at=_now(), updated_at=_now(),
        )
        session.add(app)
        session.flush()
        session.add(EmailMessage(
            user_id="default", account_id=account["account_id"], provider="imap_smtp",
            provider_message_id=sent.provider_message_id,
            rfc_message_id=sent.rfc_message_id.strip("<>"),
            direction="outbound", from_addr="applicant@example.com",
            to_addr="hr@acme.com", subject="Application", application_id=app.id,
            created_at=_now(), updated_at=_now(),
        ))
        session.commit()
        app_id = app.id

    imap.mailboxes["INBOX"].append((
        1,
        _reply_raw(
            sent.rfc_message_id, "Interview Invitation",
            "Please join the interview on 2026-11-25 14:00 (GMT+8).",
        ),
    ))
    result = service.sync_inbox(account["account_id"])
    assert result["ok"], result
    assert result["new"] == 1 and result["associated"] == 1
    assert result["human_queue"] == []
    assert result["cursor"]["uid_next"] == 2

    with factory() as session:
        assert session.get(Application, app_id).status == "INTERVIEW"
        assert session.execute(select(RecruitmentEvent)).scalars().all()
        inbound = session.execute(
            select(EmailMessage).where(EmailMessage.direction == "inbound")
        ).scalar_one()
        assert inbound.classification == "INTERVIEW_INVITATION"
        assert inbound.needs_review is False

    empty = service.sync_inbox(account["account_id"])
    assert empty["ok"] and empty["received"] == 0 and empty["new"] == 0
    assert service.get_sync_cursor(account["account_id"]).uid_next == 2

    imap.mailboxes["INBOX"].append((
        2,
        _reply_raw(
            sent.rfc_message_id, "Re: your application",
            "Thank you, but we are not moving forward.",
        ),
    ))
    second = service.sync_inbox(account["account_id"])
    assert second["ok"] and second["new"] == 1 and second["associated"] == 1
    assert second["cursor"]["uid_next"] == 3

    report = DailyReport(factory, user_id="default").build(days=1)
    assert report["replies_received"] >= 2
    assert report["events"] and report["applications_by_status"].get("REJECTED") == 1