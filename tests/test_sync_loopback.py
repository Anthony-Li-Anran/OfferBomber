"""Loopback-only SMTP/IMAP end-to-end tests for batch send & incremental sync.

No real mailbox, credential, or external network is used. Plaintext protocol is
enabled only on 127.0.0.1 loopback with explicit allow_insecure_local=True.
"""

from __future__ import annotations

import socketserver
import threading
from email.message import EmailMessage as StdEmailMessage
from pathlib import Path

import pymupdf
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from offerbomber.applications.email_provider import CredentialStore
from offerbomber.applications.email_service import EmailService
from offerbomber.applications.pipeline import ApplicationPipeline
from offerbomber.config import Settings
from offerbomber.core.jobs_service import JobsService
from offerbomber.feedback.sync import InboxSyncService
from offerbomber.profile.service import ProfileService
from offerbomber.storage.base import Base, make_engine
from offerbomber.storage.models import EmailAccount, EmailMessage


class _SmtpHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        self.wfile.write(b"220 127.0.0.1 ESMTP OfferBomber loopback\r\n")
        while True:
            line = self.rfile.readline()
            if not line:
                return
            command = line.decode("utf-8", errors="replace").strip().upper()
            if command.startswith(("EHLO", "HELO")):
                self.wfile.write(b"250-127.0.0.1\r\n250-AUTH PLAIN LOGIN\r\n250 OK\r\n")
            elif command.startswith("AUTH"):
                self.wfile.write(b"235 2.7.0 authenticated\r\n")
            elif command.startswith(("MAIL FROM", "RCPT TO")):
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

    def __init__(self, address: tuple[str, int]):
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
                if raw is None:
                    # Expunged UID placeholder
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
                validity = getattr(self.server, "uid_validity", "41")
                self.wfile.write(f"* {len(uids)} EXISTS\r\n".encode())
                self.wfile.write(f"* OK [UIDVALIDITY {validity}] UIDs valid\r\n".encode())
                self.wfile.write(
                    f"* OK [UIDNEXT {max(uids) + 1 if uids else 1}] Predicted next UID\r\n".encode()
                )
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
                        uids = [
                            uid
                            for uid, raw in mailbox
                            if raw is not None and needle in raw.decode("utf-8", errors="replace").lower()
                        ]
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

    def __init__(self, address: tuple[str, int]):
        self.mailboxes: dict[str, list[tuple[int, bytes | None]]] = {"INBOX": [], "Sent": []}
        self.uid_validity = "41"
        super().__init__(address, _ImapHandler)


@pytest.fixture()
def loopback_mail(tmp_path: Path):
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


@pytest.fixture()
def file_sessions(tmp_path: Path):
    engine = make_engine(tmp_path / "loopback_v1.db")
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, expire_on_commit=False, future=True)
    engine.dispose()


def _make_pdf(path: Path) -> Path:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Jane Doe Python Go Backend Resume Content 2026", fontsize=10)
    doc.save(str(path))
    doc.close()
    return path


def _setup_loopback_email(factory, tmp_path: Path, imap, smtp, address: str = "applicant@example.com"):
    settings = Settings()
    settings.storage.db_path = str(tmp_path / "loopback_v1.db")
    settings.storage.resumes_dir = str(tmp_path / "resumes")
    settings.email.allow_insecure_local = True
    settings.applications.send_interval_seconds = 0.0

    store = CredentialStore(base_dir=tmp_path / "credentials")
    service = EmailService(factory, settings, credential_store=store)
    acct = service.setup_account(
        address,
        incoming={
            "host": "127.0.0.1",
            "port": imap.server_address[1],
            "security": "none",
        },
        outgoing={
            "host": "127.0.0.1",
            "port": smtp.server_address[1],
            "security": "none",
        },
        secret="loopback-only-secret",
        backend="file",
        is_default=True,
    )
    assert acct["ok"] is True
    return settings, service, acct


def _raw_mail(
    uid: int,
    subject: str,
    body: str,
    *,
    sender: str = "HR <hr@acme.com>",
    in_reply_to: str = "",
    message_id: str | None = None,
) -> bytes:
    mime = StdEmailMessage()
    mime["From"] = sender
    mime["To"] = "applicant@example.com"
    mime["Subject"] = subject
    mime["Message-ID"] = message_id if message_id is not None else f"<mail-{uid}@acme.com>"
    if in_reply_to:
        mime["In-Reply-To"] = in_reply_to
        mime["References"] = in_reply_to
    mime.set_content(body)
    return mime.as_bytes()


def test_loopback_batch_send_doctor_and_bilingual_reply_sync(loopback_mail, file_sessions):
    smtp, imap, tmp_path = loopback_mail
    settings, email_svc, acct = _setup_loopback_email(file_sessions, tmp_path, imap, smtp)

    # Doctor verifies real loopback IMAP & SMTP connectivity
    doc = email_svc.doctor(acct["id"])
    assert doc["ok"] is True
    assert doc["imap_ok"] is True
    assert doc["smtp_ok"] is True

    profile_svc = ProfileService(file_sessions, resumes_dir=tmp_path / "resumes")
    pdf = _make_pdf(tmp_path / "cv.pdf")
    resume_id = profile_svc.add_resume(pdf, file_name="cv.pdf", label="后端简历")["resume"]["id"]

    jobs_svc = JobsService(file_sessions)
    jid = jobs_svc.import_jobs(
        [
            {
                "company": "Acme Corp",
                "title": "Data Analyst",
                "apply_email": "hr@acme.com",
                "description": "Analyze metrics",
            }
        ]
    )["job_ids"][0]
    jobs_svc.update_job_stage([jid], "SHORTLISTED")

    pipeline = ApplicationPipeline(file_sessions, settings, email_service=email_svc)
    draft_res = pipeline.create_drafts(
        [
            {
                "job_id": jid,
                "recipient_email": "hr@acme.com",
                "recipient_evidence": "JD 明确注明 hr@acme.com",
                "subject": "应聘数据分析师",
                "body": "您好，附件是我的简历。",
                "resume_id": resume_id,
            }
        ]
    )
    app_id = draft_res["application_ids"][0]
    assert pipeline.approve_applications([app_id])["approved"] == 1

    sent_res = pipeline.send_approved([app_id])
    assert sent_res["sent"] == 1
    assert len(smtp.messages) == 1
    raw_sent = smtp.messages[0]
    assert b"X-OfferBomber-Idempotency-Key:" in raw_sent
    assert jobs_svc.get_job(jid)["stage"] == "APPLIED"

    app_row = pipeline.list_applications(job_id=jid)[0]
    rfc_id = f"<{app_row['message_id']}>"

    # Reply 1: Bilingual Chinese interview invitation -> INTERVIEW
    imap.mailboxes["INBOX"].append(
        (
            1,
            _raw_mail(
                1,
                "面试邀请 - Data Analyst",
                "您好，请于本周五下午 14:00 参加视频面试。",
                in_reply_to=rfc_id,
                message_id="<reply-1@acme.com>",
            ),
        )
    )
    sync1 = email_svc.sync_inbox(acct["id"])
    assert sync1["ok"] is True
    assert sync1["new"] == 1
    assert sync1["associated"] == 1
    assert sync1["human_queue"] == []
    assert sync1["cursor"]["uid_next"] == 2
    assert jobs_svc.get_job(jid)["stage"] == "INTERVIEW"

    # Empty re-sync preserves cursor
    empty = email_svc.sync_inbox(acct["id"])
    assert empty["ok"] is True
    assert empty["received"] == 0
    assert empty["new"] == 0
    assert email_svc.get_sync_cursor(acct["id"]).uid_next == 2

    # Reply 2: English rejection -> REJECTED (higher rank than INTERVIEW)
    imap.mailboxes["INBOX"].append(
        (
            2,
            _raw_mail(
                2,
                "Re: your application",
                "Thank you for interviewing, we regret to inform you that we are not moving forward.",
                in_reply_to=rfc_id,
                message_id="<reply-2@acme.com>",
            ),
        )
    )
    sync2 = email_svc.sync_inbox(acct["id"])
    assert sync2["ok"] is True
    assert sync2["associated"] == 1
    assert sync2["cursor"]["uid_next"] == 3
    assert jobs_svc.get_job(jid)["stage"] == "REJECTED"


def test_1000_mail_backlog_consumed_oldest_first_without_loss(loopback_mail, file_sessions):
    smtp, imap, tmp_path = loopback_mail
    _, email_svc, acct = _setup_loopback_email(file_sessions, tmp_path, imap, smtp)

    for uid in range(1, 1001):
        imap.mailboxes["INBOX"].append(
            (uid, _raw_mail(uid, f"Batch mail {uid}", f"Routine notification {uid}"))
        )

    total = 0
    for _ in range(20):
        result = email_svc.sync_inbox(acct["id"], limit=50)
        assert result["ok"] is True
        total += result["new"]

    assert total == 1000
    with file_sessions() as session:
        rows = session.execute(select(EmailMessage)).scalars().all()
        assert len(rows) == 1000
        assert len({r.uid for r in rows}) == 1000
        db_acct = session.get(EmailAccount, acct["id"])
        assert db_acct.last_synced_uid == 1000

    assert email_svc.get_sync_cursor(acct["id"]).uid_next == 1001
    empty = email_svc.sync_inbox(acct["id"], limit=50)
    assert empty["received"] == 0 and empty["new"] == 0


def test_failed_middle_message_does_not_skip_remaining_uids(loopback_mail, file_sessions, monkeypatch):
    smtp, imap, tmp_path = loopback_mail
    _, email_svc, acct = _setup_loopback_email(file_sessions, tmp_path, imap, smtp)

    for uid in range(1, 101):
        imap.mailboxes["INBOX"].append(
            (uid, _raw_mail(uid, f"Batch mail {uid}", f"Routine notification {uid}"))
        )

    original = InboxSyncService._store_message

    def _flaky(self, **kwargs):
        if kwargs["provider_id"] == "30":
            raise RuntimeError("simulated processing failure")
        return original(self, **kwargs)

    monkeypatch.setattr(InboxSyncService, "_store_message", _flaky)
    first = email_svc.sync_inbox(acct["id"], limit=50)
    assert first["ok"] is True and first["partial"] is True and first["errors"] == 1
    assert first["new"] == 29
    assert email_svc.get_sync_cursor(acct["id"]).uid_next == 30

    monkeypatch.setattr(InboxSyncService, "_store_message", original)
    second = email_svc.sync_inbox(acct["id"], limit=50)
    assert second["ok"] is True and second["new"] == 50 and second["errors"] == 0

    with file_sessions() as session:
        uids = {row.uid for row in session.execute(select(EmailMessage)).scalars().all()}
    assert 29 in uids and 30 in uids and 79 in uids and 80 not in uids


def test_uidvalidity_epoch_change_gaps_and_deleted_uids(loopback_mail, file_sessions):
    smtp, imap, tmp_path = loopback_mail
    _, email_svc, acct = _setup_loopback_email(file_sessions, tmp_path, imap, smtp)

    imap.uid_validity = "41"
    for uid in (2, 5, 9):
        imap.mailboxes["INBOX"].append((uid, _raw_mail(uid, f"Mail {uid}", f"Body {uid}")))
    # Add an expunged UID=10 (no payload returned) so cursor still moves past it
    imap.mailboxes["INBOX"].append((10, None))

    first = email_svc.sync_inbox(acct["id"], limit=50)
    assert first["ok"] is True and first["new"] == 3 and first["deleted"] == 1
    assert email_svc.get_sync_cursor(acct["id"]).uid_next == 11

    # Epoch resets UIDVALIDITY to 99 with fresh UIDs 1, 2 (< previous uid_next 11)
    imap.uid_validity = "99"
    imap.mailboxes["INBOX"] = [
        (1, _raw_mail(1, "New epoch 1", "Body 1", message_id="<epoch2-1@acme.com>")),
        (2, _raw_mail(2, "New epoch 2", "Body 2", message_id="<epoch2-2@acme.com>")),
    ]
    second = email_svc.sync_inbox(acct["id"], limit=50)
    assert second["ok"] is True and second["new"] == 2
    cursor = email_svc.get_sync_cursor(acct["id"])
    assert cursor.uid_validity == "99" and cursor.uid_next == 3
    with file_sessions() as session:
        assert len(session.execute(select(EmailMessage)).scalars().all()) == 5


def test_multiple_accounts_maintain_independent_cursors(loopback_mail, file_sessions):
    smtp, imap, tmp_path = loopback_mail
    _, email_svc, acct1 = _setup_loopback_email(file_sessions, tmp_path, imap, smtp, "alice@example.com")
    acct2 = email_svc.setup_account(
        "bob@example.com",
        incoming={"host": "127.0.0.1", "port": imap.server_address[1], "security": "none"},
        outgoing={"host": "127.0.0.1", "port": smtp.server_address[1], "security": "none"},
        secret="loopback-2",
        backend="file",
        is_default=False,
    )
    imap.mailboxes["INBOX"].append((1, _raw_mail(1, "Mail one", "Shared loopback mailbox")))

    assert email_svc.sync_inbox(acct1["id"])["new"] == 1
    assert email_svc.sync_inbox(acct2["id"])["new"] == 1
    assert email_svc.sync_inbox(acct1["id"])["new"] == 0
    assert email_svc.sync_inbox(acct2["id"])["new"] == 0
    assert email_svc.get_sync_cursor(acct1["id"]).uid_next == 2
    assert email_svc.get_sync_cursor(acct2["id"]).uid_next == 2
