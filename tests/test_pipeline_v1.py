"""Unit and integration tests for v1 ApplicationPipeline (drafts, batch send, portal)."""

from __future__ import annotations

import smtplib
from pathlib import Path

import pymupdf
from sqlalchemy import select

from offerbomber.applications.email_provider import (
    AuthConfig,
    BaseEmailProvider,
    CredentialStore,
    DeliveryUncertain,
    EmailMessageDTO,
    ImapSmtpProvider,
    IncomingConfig,
    OutgoingConfig,
    PreparedMessage,
    ProviderUnavailable,
    SentMessage,
)
from offerbomber.applications.email_service import EmailService
from offerbomber.applications.pipeline import ApplicationPipeline
from offerbomber.core.jobs_service import JobsService
from offerbomber.profile.service import ProfileService
from offerbomber.storage.models import Application, Job, StatusEvent


def _make_pdf(path: Path, text: str = "Resume PDF content for backend engineering 2026") -> Path:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text, fontsize=10)
    doc.save(str(path))
    doc.close()
    return path


class _FakeProvider(BaseEmailProvider):
    name = "fake_smtp"

    def __init__(self, *, uncertain: bool = False, found: EmailMessageDTO | None = None, fail: bool = False):
        super().__init__()
        self.uncertain = uncertain
        self.found = found
        self.fail = fail
        self.sent: list[tuple[PreparedMessage, str]] = []
        self.lookups: list[str] = []

    def is_authorized(self) -> bool:
        return True

    def send(self, message: PreparedMessage, idempotency_key: str) -> SentMessage:
        self.sent.append((message, idempotency_key))
        if self.uncertain:
            raise DeliveryUncertain("socket closed after DATA")
        if self.fail:
            raise ProviderUnavailable("smtp 550 rejected")
        return SentMessage(
            provider_message_id=f"fake:{len(self.sent)}",
            rfc_message_id=message.rfc_message_id or "<fake@offerbomber.local>",
        )

    def find_sent_message(self, *, rfc_message_id: str = "", subject: str = "", recipient: str = "", since: str = ""):
        self.lookups.append(rfc_message_id)
        return self.found


def _seed_jobs_and_resume(session_factory, tmp_path: Path, *, count: int = 2) -> tuple[list[int], int]:
    profile_svc = ProfileService(session_factory, resumes_dir=tmp_path / "resumes")
    pdf = _make_pdf(tmp_path / "cv.pdf")
    resume_id = profile_svc.add_resume(pdf, file_name="cv.pdf", label="主简历")["resume"]["id"]

    jobs_svc = JobsService(session_factory)
    items = [
        {
            "company": f"Company {i}",
            "title": f"Backend Role {i}",
            "location": "北京",
            "apply_email": f"hr{i}@company{i}.com",
            "apply_url": f"https://company{i}.com/jobs/{i}",
        }
        for i in range(1, count + 1)
    ]
    res = jobs_svc.import_jobs(items)
    jobs_svc.update_job_stage(res["job_ids"], "SHORTLISTED")
    return res["job_ids"], resume_id


def test_draft_creation_evidence_validation_and_inline_update(session_factory, settings, tmp_path: Path):
    job_ids, resume_id = _seed_jobs_and_resume(session_factory, tmp_path, count=1)
    job_id = job_ids[0]
    pipeline = ApplicationPipeline(session_factory, settings)

    # Missing recipient_evidence is rejected
    bad = pipeline.create_drafts(
        [
            {
                "job_id": job_id,
                "recipient_email": "hr1@company1.com",
                "recipient_evidence": "",
                "subject": "应聘后端",
                "body": "您好，附件是我的简历。",
            }
        ]
    )
    assert bad["created_or_updated"] == 0
    assert any("recipient_evidence" in e for e in bad["errors"])

    # Valid draft creation defaults resume_id to default resume
    good = pipeline.create_drafts(
        [
            {
                "job_id": job_id,
                "recipient_email": "hr1@company1.com",
                "recipient_evidence": "JD原文指定投递邮箱 hr1@company1.com",
                "subject": "姓名-后端研发",
                "body": "您好，请查收附件简历。",
            }
        ]
    )
    assert good["created_or_updated"] == 1
    app_id = good["application_ids"][0]

    # Approve, then inline update resets status back to DRAFT
    approved = pipeline.approve_applications([app_id])
    assert approved["approved"] == 1

    updated = pipeline.update_draft(
        app_id,
        subject="姓名-学校-后端研发",
        body="更新后的正文内容。",
        resume_id=resume_id,
    )
    assert updated["ok"] is True
    assert updated["application"]["status"] == "DRAFT"
    assert updated["application"]["subject"] == "姓名-学校-后端研发"

    # Invalid edit (bad email or missing evidence) is rejected cleanly
    bad_edit = pipeline.update_draft(app_id, recipient_email="not-an-email")
    assert bad_edit["ok"] is False and bad_edit["error"] == "invalid_recipient"


def test_rate_limited_batch_send_daily_cap_and_duplicate_block(session_factory, settings, tmp_path: Path):
    job_ids, resume_id = _seed_jobs_and_resume(session_factory, tmp_path, count=4)
    email_svc = EmailService(session_factory, settings)
    acct = email_svc.setup_account(
        "applicant@example.com",
        incoming={"host": "127.0.0.1", "port": 143, "security": "none"},
        outgoing={"host": "127.0.0.1", "port": 25, "security": "none"},
        secret="loopback",
        backend="file",
    )
    assert acct["ok"] is True

    pipeline = ApplicationPipeline(session_factory, settings, email_service=email_svc)
    pipeline.update_settings(daily_send_limit=2, send_interval_seconds=10.0)

    drafts = [
        {
            "job_id": jid,
            "recipient_email": f"hr{idx}@company{idx}.com",
            "recipient_evidence": f"JD page {idx}",
            "subject": f"Apply role {idx}",
            "body": f"Body for role {idx}",
            "resume_id": resume_id,
        }
        for idx, jid in enumerate(job_ids, start=1)
    ]
    created = pipeline.create_drafts(drafts)
    assert created["created_or_updated"] == 4
    app_ids = created["application_ids"]

    assert pipeline.approve_applications(app_ids)["approved"] == 4

    sleeps: list[float] = []
    provider = _FakeProvider()
    res = pipeline.send_approved(
        app_ids,
        sleep_fn=sleeps.append,
        provider_override=provider,
    )
    assert res["ok"] is True
    assert res["sent"] == 2
    assert res["skipped_daily_limit"] == 2
    assert len(provider.sent) == 2
    # Interval called once between 2 actual sends (not after the last send), with jitter in [8.5, 11.5]
    assert len(sleeps) == 1
    assert 8.5 <= sleeps[0] <= 11.5

    # Job stages transitioned to APPLIED and StatusEvents recorded
    with session_factory() as session:
        for jid in job_ids[:2]:
            assert session.get(Job, jid).stage == "APPLIED"
        for jid in job_ids[2:]:
            assert session.get(Job, jid).stage == "SHORTLISTED"
        batch_events = session.execute(
            select(StatusEvent).where(StatusEvent.trigger == "batch_send")
        ).scalars().all()
        assert len(batch_events) == 2

    # Duplicate (job_id, lower(recipient_email)) send is blocked at draft, approve, and send levels
    dup_draft = pipeline.create_drafts(
        [
            {
                "job_id": job_ids[0],
                "recipient_email": "HR1@company1.com",
                "recipient_evidence": "duplicate attempt",
                "subject": "Retry",
                "body": "Duplicate body",
            }
        ]
    )
    assert dup_draft["blocked_duplicates"] == 1
    assert dup_draft["created_or_updated"] == 0

    # Even if another DRAFT was inserted directly, send_approved & approve_applications block it
    with session_factory() as session:
        sneaky = Application(
            job_id=job_ids[0],
            channel="email",
            resume_id=resume_id,
            recipient_email="HR1@COMPANY1.COM",
            recipient_evidence="manual insert",
            subject="Sneaky",
            body="Body",
            status="APPROVED",
        )
        session.add(sneaky)
        session.commit()
        sneaky_id = sneaky.id

    pipeline.update_settings(daily_send_limit=10, send_interval_seconds=0.0)
    dup_send = pipeline.send_approved([sneaky_id], provider_override=provider)
    assert dup_send["blocked_duplicate"] == 1
    assert dup_send["sent"] == 0
    assert len(provider.sent) == 2


def test_attachment_tampered_or_missing_after_approval_blocks_send(session_factory, settings, tmp_path: Path):
    job_ids, _ = _seed_jobs_and_resume(session_factory, tmp_path, count=1)
    pipeline = ApplicationPipeline(session_factory, settings)
    draft = pipeline.create_drafts(
        [
            {
                "job_id": job_ids[0],
                "recipient_email": "hr1@company1.com",
                "recipient_evidence": "JD email",
                "subject": "Apply",
                "body": "Hello",
            }
        ]
    )
    app_id = draft["application_ids"][0]
    assert pipeline.approve_applications([app_id])["approved"] == 1

    # Corrupt/remove the PDF file on disk after approval
    apps = pipeline.list_applications(status="APPROVED")
    resume_file = Path(ProfileService(session_factory).get_resume(apps[0]["resume_id"])["file_path"])
    resume_file.write_bytes(b"not-a-pdf")

    provider = _FakeProvider()
    res = pipeline.send_approved([app_id], provider_override=provider)
    assert res["failed"] == 1
    assert provider.sent == []
    assert pipeline.list_applications(job_id=job_ids[0])[0]["status"] == "FAILED"


def test_delivery_uncertain_blocks_retry_until_resolved(session_factory, settings, tmp_path: Path):
    job_ids, _ = _seed_jobs_and_resume(session_factory, tmp_path, count=2)
    pipeline = ApplicationPipeline(session_factory, settings)
    pipeline.update_settings(daily_send_limit=10, send_interval_seconds=0.0)

    drafts = pipeline.create_drafts(
        [
            {
                "job_id": job_ids[0],
                "recipient_email": "hr1@company1.com",
                "recipient_evidence": "JD 1",
                "subject": "S1",
                "body": "B1",
            },
            {
                "job_id": job_ids[1],
                "recipient_email": "hr2@company2.com",
                "recipient_evidence": "JD 2",
                "subject": "S2",
                "body": "B2",
            },
        ]
    )
    app1, app2 = drafts["application_ids"]
    pipeline.approve_applications([app1, app2])

    # Case A: uncertain delivery where Sent folder probe finds RFC Message-ID -> SENT
    found_dto = EmailMessageDTO(
        provider="fake_smtp",
        account_id="1",
        provider_message_id="sent-1",
        rfc_message_id="<verified@company1.com>",
    )
    prov_verified = _FakeProvider(uncertain=True, found=found_dto)
    res1 = pipeline.send_approved([app1], provider_override=prov_verified)
    assert res1["sent"] == 1
    assert res1["uncertain"] == 0
    assert prov_verified.lookups and prov_verified.lookups[0].startswith("<")

    # Case B: uncertain delivery without Sent proof -> UNKNOWN_DELIVERY
    prov_unverified = _FakeProvider(uncertain=True, found=None)
    res2 = pipeline.send_approved([app2], provider_override=prov_unverified)
    assert res2["uncertain"] == 1
    assert res2["sent"] == 0

    # Blind approve/edit/duplicate draft are all blocked while UNKNOWN_DELIVERY
    assert pipeline.approve_applications([app2])["approved"] == 0
    assert pipeline.update_draft(app2, subject="New")["ok"] is False
    assert (
        pipeline.create_drafts(
            [
                {
                    "job_id": job_ids[1],
                    "recipient_email": "hr2@company2.com",
                    "recipient_evidence": "JD 2",
                    "subject": "Retry",
                    "body": "Retry",
                }
            ]
        )["blocked_duplicates"]
        == 1
    )

    # Human resolves as allow_retry -> can approve & resend
    resolved = pipeline.resolve_uncertain(app2, "allow_retry")
    assert resolved["ok"] is True
    assert resolved["application"]["status"] == "FAILED"
    assert pipeline.approve_applications([app2])["approved"] == 1
    res_retry = pipeline.send_approved([app2], provider_override=_FakeProvider())
    assert res_retry["sent"] == 1


def test_mark_portal_applied_and_dashboard_summary(session_factory, settings, tmp_path: Path):
    profile_svc = ProfileService(session_factory, resumes_dir=tmp_path / "resumes")
    pdf = _make_pdf(tmp_path / "cv.pdf")
    resume_id = profile_svc.add_resume(pdf, file_name="cv.pdf", label="网申版")["resume"]["id"]

    jobs_svc = JobsService(session_factory)
    created = jobs_svc.import_jobs(
        [
            {
                "company": "腾讯",
                "title": "客户端研发",
                "apply_url": "https://careers.tencent.com/job/1",
            },
            {
                "company": "网易",
                "title": "游戏后端",
                "apply_email": "hr@163.com",
            },
        ]
    )
    portal_job, email_job = created["job_ids"]
    jobs_svc.update_job_stage([portal_job, email_job], "SHORTLISTED")

    pipeline = ApplicationPipeline(session_factory, settings)
    pipeline.create_drafts(
        [
            {
                "job_id": email_job,
                "recipient_email": "hr@163.com",
                "recipient_evidence": "JD",
                "subject": "应聘",
                "body": "正文",
            }
        ]
    )

    summary_before = pipeline.get_dashboard_summary()
    assert summary_before["pending_portal"] == 1
    assert summary_before["pending_drafts"] == 1
    assert summary_before["email_configured"] is False

    marked = pipeline.mark_portal_applied(portal_job, resume_id=resume_id, note="官网已提交")
    assert marked["ok"] is True
    assert marked["application"]["status"] == "APPLIED_MANUAL"
    assert marked["job_stage"] == "APPLIED"

    # Idempotent re-mark does not duplicate APPLIED_MANUAL row or regress later stage
    jobs_svc.update_job_stage([portal_job], "INTERVIEW")
    marked_again = pipeline.mark_portal_applied(portal_job, resume_id=resume_id)
    assert marked_again["job_stage"] == "INTERVIEW"
    assert len(pipeline.list_applications(job_id=portal_job, channel="portal")) == 1

    summary_after = pipeline.get_dashboard_summary()
    assert summary_after["pending_portal"] == 0
    assert summary_after["stages"]["INTERVIEW"] == 1


def test_smtp_authentication_error_marks_failed_not_sending(session_factory, settings, tmp_path: Path, monkeypatch):
    job_ids, resume_id = _seed_jobs_and_resume(session_factory, tmp_path, count=1)
    store = CredentialStore(base_dir=tmp_path / "creds")
    store.store("AUTH_FAIL_REF", {"username": "me@example.com", "password": "bad"}, backend="file")

    class _AuthFailSmtp:
        def __init__(self, host, port, timeout=None):
            self.esmtp_features = {}

        def ehlo(self):
            return 250, b"OK"

        def login(self, username, password):
            raise smtplib.SMTPAuthenticationError(535, b"5.7.8 Authentication failed")

        def close(self):
            return None

    monkeypatch.setattr(smtplib, "SMTP", _AuthFailSmtp)
    settings.email.allow_insecure_local = True
    provider = ImapSmtpProvider(
        "me@example.com",
        IncomingConfig(host="127.0.0.1", port=143, security="none"),
        OutgoingConfig(host="127.0.0.1", port=25, security="none"),
        AuthConfig(credential_ref="AUTH_FAIL_REF"),
        allow_insecure_local=True,
        credential_store=store,
    )

    pipeline = ApplicationPipeline(session_factory, settings)
    app_id = pipeline.create_drafts(
        [
            {
                "job_id": job_ids[0],
                "recipient_email": "hr1@company1.com",
                "recipient_evidence": "JD email",
                "subject": "Apply",
                "body": "Hello",
                "resume_id": resume_id,
            }
        ]
    )["application_ids"][0]
    assert pipeline.approve_applications([app_id])["approved"] == 1

    res = pipeline.send_approved([app_id], provider_override=provider)
    assert res["failed"] == 1
    assert res["sent"] == 0
    row = pipeline.list_applications(job_id=job_ids[0])[0]
    assert row["status"] == "FAILED"
    assert "authentication rejected" in row["error_message"].lower()


def test_update_draft_unset_vs_null_clearing_and_recipient_evidence_change(
    session_factory, settings, tmp_path: Path
):
    job_ids, resume_id = _seed_jobs_and_resume(session_factory, tmp_path, count=1)
    email_svc = EmailService(session_factory, settings)
    acct = email_svc.setup_account("me@example.com", secret="pw", backend="file")
    pipeline = ApplicationPipeline(session_factory, settings, email_service=email_svc)

    app_id = pipeline.create_drafts(
        [
            {
                "job_id": job_ids[0],
                "recipient_email": "hr1@company1.com",
                "recipient_evidence": "JD specifies hr1@company1.com",
                "subject": "Apply",
                "body": "Hello",
                "resume_id": resume_id,
                "email_account_id": acct["id"],
            }
        ]
    )["application_ids"][0]

    # Changing recipient_email without providing new recipient_evidence is rejected
    bad = pipeline.update_draft(app_id, recipient_email="other@company1.com")
    assert bad["ok"] is False
    assert bad["error"] == "missing_recipient_evidence"

    # Changing recipient_email WITH new recipient_evidence succeeds
    ok = pipeline.update_draft(
        app_id,
        recipient_email="other@company1.com",
        recipient_evidence="Updated HR contact page",
    )
    assert ok["ok"] is True
    assert ok["application"]["resume_id"] == resume_id
    assert ok["application"]["email_account_id"] == acct["id"]

    # Explicit None clears resume_id and email_account_id back to None
    cleared = pipeline.update_draft(app_id, resume_id=None, email_account_id=None)
    assert cleared["ok"] is True
    assert cleared["application"]["resume_id"] is None
    assert cleared["application"]["email_account_id"] is None
