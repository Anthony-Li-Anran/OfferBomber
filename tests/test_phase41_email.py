"""Phase 4.1: provider-agnostic email, isolation, delivery safety and tasks."""

from __future__ import annotations

import hashlib
import json
import os
import smtplib
import ssl
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from offerbomber.applications.email_presets import PRESETS, preset_for_address, preset_status
from offerbomber.applications.email_provider import (
    AuthConfig, BaseEmailProvider, CredentialStore, DeliveryUncertain, EmailAddress,
    EmailMessageDTO, ImapSmtpProvider, IncomingConfig, OutgoingConfig, PreparedMessage,
    ProviderUnavailable, SentMessage, SyncCursor, build_mime_message, parse_mime_message,
)
from offerbomber.applications.email_service import EmailService
from offerbomber.applications.pipeline import ApplicationPipeline, CHANNEL_EMAIL
from offerbomber.feedback.sync import InboxSyncService
from offerbomber.integrations.mcp.confirmations import ConfirmationStore
from offerbomber.scheduling.task_queue import TaskQueue
from offerbomber.storage.base import Base, make_engine
from offerbomber.storage.fts import ensure_fts5
from offerbomber.storage.models import (
    Application, AutomationGrant, AutomationState, EmailAccount, EmailMessage,
    EmailSendRecord, Job, RecruitmentEvent, Task,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def file_db(tmp_path):
    engine = make_engine(tmp_path / "phase41.db")
    Base.metadata.create_all(engine)
    ensure_fts5(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    yield factory, tmp_path
    engine.dispose()


@pytest.fixture()
def settings():
    from offerbomber.config import load_settings

    return load_settings(ROOT / "config.example.yaml")


@pytest.fixture()
def store(file_db):
    factory, tmp_path = file_db
    return ConfirmationStore(tmp_path / "phase41.db", session_factory=factory)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _job(factory, *, company="Acme", title="Data Analyst", email="hr@acme.com") -> Job:
    with factory() as session:
        job = Job(
            external_id=f"phase41:{company}:{title}", company=company,
            normalized_company=company.lower(), title=title,
            normalized_title=title.lower(), description="Analyze product metrics",
            source_platform="greenhouse", discovered_at=_now(),
            created_at=_now(), updated_at=_now(), fingerprint=f"phase41-{company}-{title}",
            recruitment_email=email,
        )
        session.add(job)
        session.commit()
        session.refresh(job)
        return job


def _account(factory, *, user_id="default", email="applicant@example.com") -> EmailAccount:
    with factory() as session:
        row = session.execute(
            select(EmailAccount).where(
                EmailAccount.user_id == user_id, EmailAccount.email == email
            )
        ).scalar_one_or_none()
        if row is None:
            row = EmailAccount(
                user_id=user_id, email=email, provider="imap_smtp",
                preset="custom", incoming_config="{}", outgoing_config="{}",
                auth_method="app_password", credential_ref="TEST_MAIL_CREDENTIAL",
                is_default=True, created_at=_now(), updated_at=_now(),
            )
            session.add(row)
            session.commit()
            session.refresh(row)
        return row


class _FakeProvider(BaseEmailProvider):
    name = "fake_local"

    def __init__(self, messages: list[EmailMessageDTO] | None = None, *, uncertain=False, found=None):
        super().__init__()
        self.messages = list(messages or [])
        self.sent: list[tuple[PreparedMessage, str]] = []
        self.uncertain = uncertain
        self.found = found
        self.lookups: list[str] = []

    def is_authorized(self) -> bool:
        return True

    def list_messages(self, cursor=None, *, limit=50, folder=None):
        self.set_sync_cursor("current", SyncCursor(
            folder=folder or "INBOX", uid_validity="1",
            uid_next=100, updated_at=_now().isoformat(),
        ))
        return list(self.messages)

    def send(self, message, idempotency_key):
        self.sent.append((message, idempotency_key))
        if self.uncertain:
            raise DeliveryUncertain("connection lost after DATA")
        return SentMessage(
            provider_message_id=f"provider:{len(self.sent)}",
            rfc_message_id=message.rfc_message_id or "",
        )

    def find_sent_message(self, *, rfc_message_id="", subject="", recipient="", since=""):
        self.lookups.append(rfc_message_id)
        return self.found


def _prepare_and_approve(pipeline, store, app_id, **kwargs):
    prepared = pipeline.prepare(
        app_id, channel=CHANNEL_EMAIL, recipient="hr@acme.com",
        subject="Application", body="Dear hiring team, please consider me.",
        **kwargs,
    )
    assert prepared["ok"], prepared
    assert store.approve(prepared["confirmation_token"], user_id="default")
    return prepared


# ---------------- provider presets and MIME ----------------


def test_provider_presets_cover_major_mailboxes_without_credentials():
    assert preset_for_address("me@qq.com").key == "qq"
    assert preset_for_address("me@foxmail.com").key == "qq"
    assert preset_for_address("me@163.com").key == "163"
    assert preset_for_address("me@126.com").key == "126"
    assert preset_for_address("me@outlook.com").key == "outlook"
    assert preset_for_address("me@139.com").key == "139"
    assert preset_for_address("me@189.cn").key == "189"
    assert preset_for_address("me@example.com") is None
    assert PRESETS["outlook"].outgoing.security == "starttls"
    assert PRESETS["163"].auth.method == "app_password"
    assert all("password" not in p.auth.credential_ref.lower() for p in PRESETS.values())
    assert set(preset_status()) == set(PRESETS)


def test_parse_mime_handles_chinese_multipart_and_attachment(tmp_path):
    pdf = tmp_path / "resume.pdf"
    pdf.write_bytes(b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\n%%EOF\n")
    mime = build_mime_message(
        PreparedMessage(
            to="hr@acme.com", subject="应聘数据分析师",
            body="您好，我对这个岗位很感兴趣。", html_body="<p>您好</p>",
            attachment_path=str(pdf), rfc_message_id="<fixed@offerbomber.local>",
        ),
        from_address="applicant@example.com",
    )
    dto = parse_mime_message(
        mime.as_bytes(), provider="imap_smtp", account_id="1", provider_message_id="7"
    )
    assert dto.subject == "应聘数据分析师"
    assert "很感兴趣" in dto.text_body
    assert "您好" in dto.html_body
    assert dto.rfc_message_id == "<fixed@offerbomber.local>"
    assert dto.attachments[0].filename == "resume.pdf"
    assert dto.attachments[0].sha256 == hashlib.sha256(pdf.read_bytes()).hexdigest()


def test_credential_store_file_fallback_and_invalid_reference(tmp_path, monkeypatch):
    base = tmp_path / "credentials"
    store = CredentialStore(base_dir=base)
    monkeypatch.setenv("OFFERBOMBER_PHASE41_MAIL", str(base / "OFFERBOMBER_PHASE41_MAIL.json"))
    assert store.store("OFFERBOMBER_PHASE41_MAIL", {"password": "secret"}, backend="file")
    assert store.resolve("OFFERBOMBER_PHASE41_MAIL")["password"] == "secret"
    if os.name != "nt":
        assert os.stat(base / "OFFERBOMBER_PHASE41_MAIL.json").st_mode & 0o777 == 0o600
    with pytest.raises(ProviderUnavailable):
        store.resolve("../invalid-ref")
    store.delete("OFFERBOMBER_PHASE41_MAIL")
    with pytest.raises(ProviderUnavailable):
        store.resolve("OFFERBOMBER_PHASE41_MAIL")


def test_imap_cursor_preserves_uid_next_when_inbox_has_no_new_mail(monkeypatch):
    class _EmptyImap:
        def select(self, folder, readonly=True):
            return "OK", [b"1 OK [UIDVALIDITY 9] ok"]

        def uid(self, command, *args):
            return "OK", [b""]

        def close(self):
            return "OK", [b""]

        def logout(self):
            return "OK", [b""]

    provider = ImapSmtpProvider(
        "applicant@example.com",
        IncomingConfig(host="imap.example.com", port=993, security="ssl"),
        OutgoingConfig(host="smtp.example.com", port=465, security="ssl"),
        AuthConfig(credential_ref="TEST_MAIL_CREDENTIAL"),
    )
    monkeypatch.setattr(provider, "_imap", lambda: _EmptyImap())
    provider.set_sync_cursor("applicant@example.com", SyncCursor(uid_validity="9", uid_next=41))
    cursor = provider.get_sync_cursor("applicant@example.com")
    assert provider.list_messages(cursor) == []
    assert provider.get_sync_cursor("applicant@example.com").uid_next == 41


# ---------------- account isolation and sync ----------------


def test_email_service_isolates_accounts_and_never_returns_credentials(file_db, settings):
    factory, tmp_path = file_db
    settings.storage.db_path = str(tmp_path / "phase41.db")
    alice = EmailService(factory, settings, user_id="alice")
    bob = EmailService(factory, settings, user_id="bob")
    incoming = {"protocol": "imap", "host": "imap.example.com", "port": 993, "security": "ssl"}
    outgoing = {"protocol": "smtp", "host": "smtp.example.com", "port": 465, "security": "ssl"}
    alice.add_account(
        "alice@example.com", incoming=incoming, outgoing=outgoing,
        auth_method="app_password", credential_ref="ALICE_MAIL", is_default=True,
    )
    bob.add_account(
        "bob@example.com", incoming=incoming, outgoing=outgoing,
        auth_method="app_password", credential_ref="BOB_MAIL", is_default=True,
    )
    assert [a["email"] for a in alice.list_accounts()] == ["alice@example.com"]
    assert [a["email"] for a in bob.list_accounts()] == ["bob@example.com"]
    status_json = json.dumps(alice.status(), ensure_ascii=False)
    assert "ALICE_MAIL" in status_json and "BOB_MAIL" not in status_json
    assert "secret" not in status_json
    with pytest.raises(ProviderUnavailable):
        alice.provider(9999)


def test_sync_associates_by_rfc_headers_and_queues_ambiguous_mail(file_db, settings):
    factory, tmp_path = file_db
    settings.storage.db_path = str(tmp_path / "phase41.db")
    account = _account(factory)
    job = _job(factory)
    with factory() as session:
        app = Application(
            user_id="default", job_id=job.id, status="SUBMITTED",
            channel=CHANNEL_EMAIL, created_at=_now(), updated_at=_now(),
        )
        session.add(app)
        session.flush()
        session.add(EmailMessage(
            user_id="default", account_id=account.id, provider="fake_local",
            provider_message_id="out-1", rfc_message_id="<out-1@offerbomber.local>",
            direction="outbound", from_addr="applicant@example.com",
            to_addr="hr@acme.com", subject="Application", application_id=app.id,
            created_at=_now(), updated_at=_now(),
        ))
        session.commit()
    inbound = EmailMessageDTO(
        provider="fake_local", account_id=str(account.id), provider_message_id="2",
        in_reply_to="<out-1@offerbomber.local>",
        references="<out-1@offerbomber.local>",
        sender=EmailAddress(name="HR", address="hr@acme.com"),
        subject="Interview Invitation - Data Analyst at Acme",
        text_body="Please join the interview on 2026-11-25 14:00 (GMT+8).",
    )
    ambiguous = EmailMessageDTO(
        provider="fake_local", account_id=str(account.id), provider_message_id="3",
        sender=EmailAddress(name="Unknown", address="someone@example.net"),
        subject="Hello", text_body="Just checking in.",
    )
    service = InboxSyncService(factory)
    result = service.sync(_FakeProvider([inbound, ambiguous]), account_id=account.id)
    assert result["ok"] and result["new"] == 2 and result["associated"] == 1
    assert len(result["human_queue"]) >= 1
    with factory() as session:
        assert session.get(Application, app.id).status == "INTERVIEW"
        rows = session.execute(
            select(EmailMessage).where(EmailMessage.direction == "inbound")
        ).scalars().all()
        assert len(rows) == 2
        assert sum(1 for row in rows if row.needs_review) >= 1
        assert session.execute(select(RecruitmentEvent)).scalars().all()


def test_sync_duplicate_provider_id_is_not_inserted_twice(file_db):
    factory, _ = file_db
    account = _account(factory)
    message = EmailMessageDTO(
        provider="fake_local", account_id=str(account.id), provider_message_id="same-id",
        sender=EmailAddress(name="HR", address="hr@acme.com"),
        subject="Re: your application", text_body="We are not moving forward.",
    )
    service = InboxSyncService(factory)
    first = service.sync(_FakeProvider([message]), account_id=account.id)
    second = service.sync(_FakeProvider([message]), account_id=account.id)
    assert first["new"] == 1 and second["duplicates"] == 1 and second["new"] == 0


# ---------------- pipeline safety ----------------


def test_send_is_idempotent_and_replay_does_not_send_twice(file_db, store):
    factory, _ = file_db
    _job(factory)
    pipeline = ApplicationPipeline(factory, store)
    pipeline.set_mode("ASSISTED", max_per_day=5)
    app_id, _ = pipeline.ensure_application(1)
    prepared = _prepare_and_approve(pipeline, store, app_id)
    provider = _FakeProvider()
    first = pipeline.submit(prepared["confirmation_token"], provider, allow_write=True)
    assert first["ok"] and first["status"] == "SUBMITTED"
    assert len(provider.sent) == 1

    record = store.get_record(prepared["confirmation_token"], user_id="default")
    replay_token = store.create(
        json.loads(record["plan_snapshot"]), user_id="default",
        action="submit_application", plan_sha256=record["plan_sha256"],
        plan_snapshot=json.loads(record["plan_snapshot"]),
    )
    assert store.approve(replay_token, user_id="default")
    replay = pipeline.submit(replay_token, provider, allow_write=True)
    assert replay["ok"] and replay["idempotent_replay"] is True
    assert len(provider.sent) == 1


def test_attachment_change_after_approval_blocks_send(file_db, store, tmp_path):
    factory, _ = file_db
    _job(factory)
    pdf = tmp_path / "resume.pdf"
    pdf.write_bytes(b"%PDF-1.4\noriginal\n%%EOF\n")
    pipeline = ApplicationPipeline(factory, store)
    pipeline.set_mode("ASSISTED", max_per_day=5)
    app_id, _ = pipeline.ensure_application(1)
    prepared = _prepare_and_approve(pipeline, store, app_id, attachment_path=str(pdf))
    pdf.write_bytes(b"%PDF-1.4\nchanged after approval\n%%EOF\n")
    provider = _FakeProvider()
    result = pipeline.submit(prepared["confirmation_token"], provider, allow_write=True)
    assert result["ok"] is False and "attachment changed" in result["error"]
    assert provider.sent == []
    with factory() as session:
        assert session.get(Application, app_id).status == "FAILED"


def test_uncertain_delivery_verifies_by_rfc_message_id_not_idempotency_key(file_db, store):
    factory, _ = file_db
    _job(factory)
    pipeline = ApplicationPipeline(factory, store)
    pipeline.set_mode("ASSISTED", max_per_day=5)
    app_id, _ = pipeline.ensure_application(1)
    prepared = _prepare_and_approve(pipeline, store, app_id)
    found = EmailMessageDTO(
        provider="fake_local", account_id="1", provider_message_id="sent-1",
        rfc_message_id=prepared["confirmation_token"],
    )
    provider = _FakeProvider(uncertain=True, found=found)
    result = pipeline.submit(prepared["confirmation_token"], provider, allow_write=True)
    assert result["ok"] and result["status"] == "SUBMITTED"
    assert provider.lookups and provider.lookups[0].startswith("<")
    assert provider.lookups[0] != f"app:{app_id}:{prepared['payload_sha256']}"


def test_uncertain_delivery_without_sent_evidence_stays_unknown(file_db, store):
    factory, _ = file_db
    _job(factory)
    pipeline = ApplicationPipeline(factory, store)
    pipeline.set_mode("ASSISTED", max_per_day=5)
    app_id, _ = pipeline.ensure_application(1)
    prepared = _prepare_and_approve(pipeline, store, app_id)
    result = pipeline.submit(
        prepared["confirmation_token"], _FakeProvider(uncertain=True), allow_write=True
    )
    assert result["ok"] is False and result["status"] == "UNKNOWN_DELIVERY"
    assert result["manual_action_required"] is True
    with factory() as session:
        row = session.execute(select(EmailSendRecord)).scalar_one()
        assert row.send_status == "UNKNOWN_DELIVERY"


def test_manual_channel_requires_human_evidence_before_submitted(file_db, store):
    factory, _ = file_db
    _job(factory)
    pipeline = ApplicationPipeline(factory, store)
    pipeline.set_mode("ASSISTED", max_per_day=5)
    app_id, _ = pipeline.ensure_application(1, channel="OFFICIAL_FORM")
    prepared = pipeline.prepare(
        app_id, channel="OFFICIAL_FORM", recipient="",
        subject="Application", body="Submitted through company portal",
    )
    assert store.approve(prepared["confirmation_token"], user_id="default")
    result = pipeline.submit(prepared["confirmation_token"], allow_write=True)
    assert result["status"] == "MANUAL_ACTION_REQUIRED"
    with factory() as session:
        assert session.get(Application, app_id).status == "MANUAL_ACTION_REQUIRED"
    confirmed = pipeline.confirm_manual_submission(
        app_id, evidence="confirmation email from portal", allow_write=True
    )
    assert confirmed["status"] == "SUBMITTED"


def test_auto_grant_validation_limits_and_revocation(file_db, store):
    factory, _ = file_db
    account = _account(factory)
    pipeline = ApplicationPipeline(factory, store)
    pipeline.set_mode("AUTO", max_per_day=10)
    future = _now() + timedelta(days=1)
    assert pipeline.grant_auto(account.id, CHANNEL_EMAIL, allow_write=False)["error"] == "write_not_allowed"
    assert pipeline.grant_auto(account.id, CHANNEL_EMAIL, daily_limit=0, expires_at=future, allow_write=True)["error"] == "invalid_grant"
    grant = pipeline.grant_auto(
        account.id, CHANNEL_EMAIL, daily_limit=3, weekly_limit=9,
        max_per_company=1, expires_at=future, allow_write=True,
    )
    assert grant["ok"] and pipeline.list_grants()[0]["weekly_limit"] == 9
    assert pipeline.revoke_auto(grant["grant_id"], allow_write=True)["revoked"] is True
    assert pipeline.list_grants()[0]["revoked"] is True


def test_auto_grant_enforces_weekly_cap_and_company_repetition(file_db, store):
    factory, _ = file_db
    account = _account(factory)
    _job(factory, company="Acme", title="Data Analyst")
    _job(factory, company="Acme", title="Data Scientist")
    provider = _FakeProvider()

    class _EmailService:
        def provider(self, account_id=None):
            return provider

        def _account_row(self, account_id=None):
            return None

    pipeline = ApplicationPipeline(factory, store, email_service=_EmailService())
    pipeline.set_mode("AUTO", max_per_day=10)
    future = _now() + timedelta(days=1)
    assert pipeline.grant_auto(
        account.id, CHANNEL_EMAIL, daily_limit=10, weekly_limit=10,
        max_per_company=1, expires_at=future, allow_write=True,
    )["ok"]
    for job_id in (1, 2):
        app_id, _ = pipeline.ensure_application(job_id)
        prepared = pipeline.prepare(
            app_id, channel=CHANNEL_EMAIL, recipient="hr@acme.com",
            subject="Application", body="Dear hiring team, please consider me.",
            account_id=account.id,
        )
        assert prepared["ok"]
    result = pipeline.auto_run(max_items=5, allow_write=True)
    assert result["ok"] and result["sent"] == 1 and result["skipped"] == 1
    assert len(provider.sent) == 1


def test_mcp_prepare_uses_unified_email_service_not_hardcoded_gmail(file_db, settings):
    factory, tmp_path = file_db
    settings.storage.db_path = str(tmp_path / "phase41.db")
    account = _account(factory)
    service = EmailService(factory, settings)
    result = service.status()
    assert result["ok"] and result["accounts"][0]["provider"] == "imap_smtp"
    assert "gmail" not in json.dumps(result).lower()


# ---------------- scheduler ----------------


def test_task_queue_executes_real_handlers_and_reschedules(file_db):
    factory, _ = file_db
    with factory() as session:
        session.add(AutomationState(
            user_id="default", paused=False, mode="ASSISTED",
            max_per_day=5, created_at=_now(), updated_at=_now(),
        ))
        session.commit()
    queue = TaskQueue(factory)
    queue.enqueue(
        "CHECK_EVENTS", {"probe": True},
        schedule_key="check-events", interval_minutes=60,
    )
    called: list[dict] = []
    result = queue.run_due({"CHECK_EVENTS": lambda payload: called.append(payload) or {"ok": True}})
    assert result["executed"] == 1 and called == [{"probe": True}]
    with factory() as session:
        tasks = session.execute(select(Task).order_by(Task.id)).scalars().all()
        assert tasks[0].status == "DONE"
        assert len(tasks) == 2 and tasks[1].status == "PENDING"
        assert tasks[1].scheduled_at > tasks[0].scheduled_at


# ---------------- transport security and CLI ----------------


def test_plaintext_protocol_requires_explicit_loopback_opt_in():
    incoming = IncomingConfig(host="127.0.0.1", port=143, security="none")
    outgoing = OutgoingConfig(host="127.0.0.1", port=25, security="none")
    auth = AuthConfig(credential_ref="TEST_MAIL_CREDENTIAL")
    with pytest.raises(ProviderUnavailable):
        ImapSmtpProvider("applicant@example.com", incoming, outgoing, auth)
    provider = ImapSmtpProvider(
        "applicant@example.com", incoming, outgoing, auth, allow_insecure_local=True
    )
    assert provider.allow_insecure_local is True


def test_smtp_starttls_uses_certificate_verification(monkeypatch):
    captured: dict[str, object] = {}

    class _Smtp:
        esmtp_features = {"starttls": "STARTTLS"}

        def __init__(self, host, port, timeout=None):
            captured["host"] = host
            captured["port"] = port

        def ehlo(self):
            return 250, b"250-STARTTLS\r\n"

        def starttls(self, context=None):
            captured["context"] = context
            return 220, b"ready"

        def login(self, username, password):
            captured["username"] = username
            return 235, b"authenticated"

        def close(self):
            return None

    monkeypatch.setattr(smtplib, "SMTP", _Smtp)
    provider = ImapSmtpProvider(
        "applicant@example.com",
        IncomingConfig(host="imap.example.com", security="ssl"),
        OutgoingConfig(host="smtp.example.com", port=587, security="starttls"),
        AuthConfig(credential_ref="TEST_MAIL_CREDENTIAL"),
    )

    class _Credentials:
        def resolve(self, ref):
            return {"username": "applicant@example.com", "password": "app-code"}

    provider.credentials = _Credentials()
    client = provider._smtp()
    assert client is not None
    assert captured["port"] == 587
    context = captured["context"]
    assert isinstance(context, ssl.SSLContext)
    assert context.check_hostname is True
    assert context.verify_mode == ssl.CERT_REQUIRED


def test_cli_exposes_email_and_worker_commands():
    from typer.testing import CliRunner

    from offerbomber.cli import app

    runner = CliRunner()
    email_help = runner.invoke(app, ["email", "--help"])
    assert email_help.exit_code == 0
    for command in ("setup", "add", "list", "doctor", "test", "disconnect"):
        assert command in email_help.stdout
    agent_help = runner.invoke(app, ["agent", "--help"])
    assert agent_help.exit_code == 0
    for command in ("run-once", "worker", "schedule", "status", "pause"):
        assert command in agent_help.stdout
