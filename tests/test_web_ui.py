"""Tests for OfferBomber v1.0 Zero-Node.js Built-in Web Dashboard & REST API."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient

from offerbomber.app import AppContext
from offerbomber.applications.email_provider import (
    BaseEmailProvider,
    CredentialStore,
    DeliveryUncertain,
    EmailAddress,
    EmailMessageDTO,
    PreparedMessage,
    SentMessage,
)
from offerbomber.applications.email_service import EmailService
from offerbomber.applications.pipeline import ApplicationPipeline
from offerbomber.config import Settings
from offerbomber.core.jobs_service import JobsService
from offerbomber.storage.base import run_migrations
from offerbomber.storage.models import Resume
from offerbomber.web import create_web_app


def _make_pdf_bytes(text: str = "Backend Engineer 2026 Python Go Resume Content") -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text, fontsize=11)
    raw = doc.tobytes()
    doc.close()
    return raw


class _FakeWebProvider(BaseEmailProvider):
    name = "fake_web_mail"

    def __init__(self, *, uncertain: bool = False, inbound: list[EmailMessageDTO] | None = None):
        super().__init__()
        self.uncertain = uncertain
        self.inbound = list(inbound or [])
        self.sent: list[tuple[PreparedMessage, str]] = []

    def is_authorized(self) -> bool:
        return True

    def send(self, message: PreparedMessage, idempotency_key: str) -> SentMessage:
        self.sent.append((message, idempotency_key))
        if self.uncertain:
            raise DeliveryUncertain("timeout after DATA")
        return SentMessage(
            provider_message_id=f"web-{len(self.sent)}",
            rfc_message_id=message.rfc_message_id or "<web-1@offerbomber.local>",
        )

    def find_sent_message(self, *, rfc_message_id: str = "", subject: str = "", recipient: str = "", since: str = ""):
        return None

    def list_messages(self, cursor=None, *, limit=50, folder=None):
        return list(self.inbound)


@pytest.fixture()
def web_env(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "web_test.db"
    resumes_dir = tmp_path / "resumes"
    creds_dir = tmp_path / "creds"
    run_migrations(db_path)

    settings = Settings.model_validate(
        {
            "app": {"ui_host": "127.0.0.1", "ui_port": 8765},
            "applications": {"daily_send_limit": 10, "send_interval_seconds": 0.0},
            "email": {"allow_insecure_local": True},
            "storage": {"db_path": str(db_path), "resumes_dir": str(resumes_dir)},
        }
    )
    ctx = AppContext(settings)
    store = CredentialStore(base_dir=creds_dir)
    monkeypatch.setattr(store, "keyring_available", lambda: False)

    email_svc = EmailService(ctx.sessions, settings, credential_store=store)
    pipeline = ApplicationPipeline(ctx.sessions, settings, email_service=email_svc)
    app = create_web_app(ctx, email_service=email_svc, pipeline=pipeline)
    client = TestClient(app)
    yield {
        "ctx": ctx,
        "client": client,
        "email_svc": email_svc,
        "pipeline": pipeline,
        "store": store,
        "tmp_path": tmp_path,
        "resumes_dir": resumes_dir,
    }
    ctx.close()


def test_static_assets_four_views_and_xss_safety(web_env):
    client: TestClient = web_env["client"]

    # Default binding in Settings is strictly 127.0.0.1
    assert web_env["ctx"].settings.app.ui_host == "127.0.0.1"

    idx = client.get("/")
    assert idx.status_code == 200
    html = idx.text
    for view_id in ("view-screening", "view-apply", "view-kanban", "view-profile"):
        assert view_id in html
    assert "apply-tab-email" in html
    assert "apply-tab-portal" in html
    assert "kpi-shortlisted" in html
    assert "shortlisted-email-queue" in html
    # Zero external CDN links in index.html
    assert not re.search(r'<script[^>]+src=["\']https?://', html, re.IGNORECASE)
    assert not re.search(r'<link[^>]+href=["\']https?://', html, re.IGNORECASE)

    js = client.get("/static/app.js")
    assert js.status_code == 200
    js_text = js.text
    # Zero innerHTML usage anywhere in app.js
    assert "innerHTML" not in js_text
    assert "textContent" in js_text
    assert "renderShortlistedEmailQueue" in js_text
    assert "^https?://" in js_text or "https?:\\/\\/" in js_text

    css = client.get("/static/styles.css")
    assert css.status_code == 200
    assert ".kanban-board" in css.text

    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json() == {"ok": True, "version": "1.0.0"}


def test_profile_and_resume_upload_download_path_safety(web_env):
    client: TestClient = web_env["client"]

    # Profile read & update
    r0 = client.get("/api/profile")
    assert r0.status_code == 200
    assert r0.json()["ok"] is True

    r_put = client.put(
        "/api/profile",
        json={
            "name": "张三",
            "phone": "13800138000",
            "email": "zhangsan@example.com",
            "school": "清华大学",
            "major": "计算机科学与技术",
            "degree": "硕士",
            "graduation_year": "2026",
            "target_roles": ["后端开发", "AI Infra"],
            "target_cities": ["北京", "上海"],
            "self_intro": "熟悉 Python 与分布式系统。",
            "links": {"github": "https://github.com/zhangsan"},
        },
    )
    assert r_put.status_code == 200
    prof = r_put.json()["profile"]
    assert prof["name"] == "张三"
    assert prof["target_roles"] == ["后端开发", "AI Infra"]

    # Reject non-PDF upload
    bad_up = client.post(
        "/api/resumes",
        files={"file": ("not_pdf.txt", b"plain text", "text/plain")},
        data={"label": "坏文件"},
    )
    assert bad_up.status_code == 400

    # Valid PDF upload
    pdf1 = _make_pdf_bytes("Resume V1 Python Go Distributed Systems 2026")
    pdf2 = _make_pdf_bytes("Resume V2 C++ High Performance Systems 2026")
    up1 = client.post(
        "/api/resumes",
        files={"file": ("backend_v1.pdf", pdf1, "application/pdf")},
        data={"label": "后端版", "tags": "Python,Go", "is_default": "true"},
    )
    assert up1.status_code == 200
    res1 = up1.json()["resume"]
    assert res1["is_default"] is True
    assert up1.json()["extractable"] is True

    up2 = client.post(
        "/api/resumes",
        files={"file": ("cpp_v2.pdf", pdf2, "application/pdf")},
        data={"label": "C++版", "tags": "C++", "is_default": "false"},
    )
    assert up2.status_code == 200
    res2 = up2.json()["resume"]

    # Download PDF
    dl = client.get(f"/api/resumes/{res1['id']}/file")
    assert dl.status_code == 200
    assert dl.headers["content-type"].startswith("application/pdf")
    assert dl.content.startswith(b"%PDF-")

    # Path safety: DB record pointing outside resumes_dir must be rejected with 403
    outside_pdf = web_env["tmp_path"] / "outside_secret.pdf"
    outside_pdf.write_bytes(_make_pdf_bytes("Secret"))
    with web_env["ctx"].session() as session:
        bad_row = Resume(
            label="Tampered",
            file_name="outside_secret.pdf",
            file_path=str(outside_pdf),
            file_sha256="deadbeef" * 8,
            extracted_text="",
            tags="[]",
            is_default=False,
        )
        session.add(bad_row)
        session.commit()
        bad_id = bad_row.id

    dl_bad = client.get(f"/api/resumes/{bad_id}/file")
    assert dl_bad.status_code == 403

    # Set default & delete
    set_def = client.post(f"/api/resumes/{res2['id']}/default")
    assert set_def.status_code == 200
    assert set_def.json()["resume"]["is_default"] is True

    deleted = client.delete(f"/api/resumes/{res1['id']}")
    assert deleted.status_code == 200
    assert len(client.get("/api/resumes").json()["resumes"]) == 2


def test_jobs_import_filter_stage_and_timeline(web_env):
    client: TestClient = web_env["client"]

    imp = client.post(
        "/api/jobs/import",
        json={
            "jobs": [
                {
                    "company": "字节跳动",
                    "title": "后端开发实习生",
                    "location": "北京",
                    "apply_email": "hr@bytedance.com",
                    "apply_url": "https://jobs.bytedance.com/1",
                },
                {
                    "company": "腾讯",
                    "title": "客户端开发",
                    "location": "深圳",
                    "apply_url": "https://careers.tencent.com/2",
                },
            ]
        },
    )
    assert imp.status_code == 200
    assert imp.json()["created"] == 2
    j1, j2 = imp.json()["job_ids"]

    # Score one job via JobsService
    JobsService(web_env["ctx"].sessions).update_job_matches(
        [{"job_id": j1, "match_score": 91.5, "match_reason": "Python/Go 高度匹配"}]
    )

    # Filter by channel, location, min_score, query
    q_res = client.get("/api/jobs", params={"channel": "both", "location": "北京", "min_score": 80, "q": "字节"})
    assert q_res.status_code == 200
    assert q_res.json()["total"] == 1
    assert q_res.json()["jobs"][0]["id"] == j1

    # Batch stage & patch
    st = client.post("/api/jobs/stage", json={"job_ids": [j1, j2], "stage": "SHORTLISTED", "note": "精选"})
    assert st.status_code == 200
    assert st.json()["updated"] == 2

    patched = client.patch(f"/api/jobs/{j2}", json={"notes": "官网内推"})
    assert patched.status_code == 200
    assert patched.json()["job"]["notes"] == "官网内推"

    events = client.get(f"/api/jobs/{j1}/events")
    assert events.status_code == 200
    assert len(events.json()["events"]) == 2
    assert events.json()["events"][1]["to_stage"] == "SHORTLISTED"


def test_applications_draft_edit_approve_confirm_send_uncertain_and_portal(web_env, monkeypatch):
    client: TestClient = web_env["client"]

    # Seed resume & jobs
    up = client.post(
        "/api/resumes",
        files={"file": ("cv.pdf", _make_pdf_bytes(), "application/pdf")},
        data={"label": "主简历", "is_default": "true"},
    )
    resume_id = up.json()["resume"]["id"]

    imp = client.post(
        "/api/jobs/import",
        json={
            "jobs": [
                {"company": "ByteDance", "title": "Backend Intern", "apply_email": "hr1@bd.com"},
                {"company": "Tencent", "title": "Go Intern", "apply_email": "hr2@tx.com"},
                {"company": "Alibaba", "title": "Java Intern", "apply_url": "https://talent.alibaba.com/1"},
            ]
        },
    )
    j_email1, j_email2, j_portal = imp.json()["job_ids"]
    client.post("/api/jobs/stage", json={"job_ids": [j_email1, j_email2, j_portal], "stage": "SHORTLISTED"})

    # Create drafts
    drafts = client.post(
        "/api/applications/drafts",
        json={
            "drafts": [
                {
                    "job_id": j_email1,
                    "recipient_email": "hr1@bd.com",
                    "recipient_evidence": "JD 邮箱",
                    "subject": "应聘 Backend Intern",
                    "body": "您好，附件为简历。",
                    "resume_id": resume_id,
                },
                {
                    "job_id": j_email2,
                    "recipient_email": "hr2@tx.com",
                    "recipient_evidence": "JD 邮箱2",
                    "subject": "应聘 Go Intern",
                    "body": "您好，期待面试。",
                    "resume_id": resume_id,
                },
            ]
        },
    )
    assert drafts.status_code == 200
    app1, app2 = drafts.json()["application_ids"]

    # Seed account so _resolve_sender_account & email_account_id tests work
    acct_res = web_env["email_svc"].setup_account(
        "me@example.com",
        incoming={"host": "127.0.0.1", "port": 143, "security": "none"},
        outgoing={"host": "127.0.0.1", "port": 25, "security": "none"},
        secret="pw",
        backend="file",
    )
    acct_id = acct_res["id"]

    # Inline edit & validation
    bad_patch = client.patch(f"/api/applications/{app1}", json={"recipient_email": "invalid"})
    assert bad_patch.status_code == 400

    # Changing recipient_email without providing recipient_evidence MUST return 400
    no_ev_patch = client.patch(f"/api/applications/{app1}", json={"recipient_email": "other@bd.com"})
    assert no_ev_patch.status_code == 400

    # Bind email_account_id, then clear both resume_id and email_account_id back to None
    bind_patch = client.patch(
        f"/api/applications/{app1}",
        json={"subject": "张三-Backend Intern", "email_account_id": acct_id},
    )
    assert bind_patch.status_code == 200
    assert bind_patch.json()["application"]["subject"] == "张三-Backend Intern"
    assert bind_patch.json()["application"]["email_account_id"] == acct_id
    assert bind_patch.json()["application"]["resume_id"] == resume_id

    clear_patch = client.patch(
        f"/api/applications/{app1}",
        json={"resume_id": None, "email_account_id": None},
    )
    assert clear_patch.status_code == 200
    assert clear_patch.json()["application"]["resume_id"] is None
    assert clear_patch.json()["application"]["email_account_id"] is None

    # Re-attach resume_id before approve/send
    reattach_patch = client.patch(f"/api/applications/{app1}", json={"resume_id": resume_id})
    assert reattach_patch.status_code == 200
    assert reattach_patch.json()["application"]["resume_id"] == resume_id

    # Approve both
    apr = client.post("/api/applications/approve", json={"application_ids": [app1, app2]})
    assert apr.status_code == 200
    assert apr.json()["approved"] == 2

    # Send WITHOUT confirm=true MUST return 400
    no_confirm = client.post("/api/applications/send", json={"application_ids": [app1]})
    assert no_confirm.status_code == 400
    with_false = client.post("/api/applications/send", json={"application_ids": [app1], "confirm": False})
    assert with_false.status_code == 400

    # Mock EmailService.provider to return fake SMTP provider
    fake_ok = _FakeWebProvider(uncertain=False)
    monkeypatch.setattr(web_env["email_svc"], "provider", lambda _acct_id=None: fake_ok)

    sent_res = client.post("/api/applications/send", json={"application_ids": [app1], "confirm": True})
    assert sent_res.status_code == 200
    assert sent_res.json()["sent"] == 1
    assert len(fake_ok.sent) == 1

    # Editing SENT application must be rejected
    edit_sent = client.patch(f"/api/applications/{app1}", json={"subject": "Tamper"})
    assert edit_sent.status_code == 400

    # Simulate UNKNOWN_DELIVERY on app2
    fake_uncertain = _FakeWebProvider(uncertain=True)
    monkeypatch.setattr(web_env["email_svc"], "provider", lambda _acct_id=None: fake_uncertain)
    unc_res = client.post("/api/applications/send", json={"application_ids": [app2], "confirm": True})
    assert unc_res.status_code == 200
    assert unc_res.json()["uncertain"] == 1

    # Editing UNKNOWN_DELIVERY is rejected
    assert client.patch(f"/api/applications/{app2}", json={"subject": "Retry"}).status_code == 400

    # Resolve uncertain -> allow_retry -> approve -> resend
    res_unc = client.post(f"/api/applications/{app2}/resolve-uncertain", json={"action": "allow_retry"})
    assert res_unc.status_code == 200
    assert res_unc.json()["application"]["status"] == "FAILED"

    # Portal mark applied
    portal_res = client.post(
        "/api/applications/mark-portal",
        json={"job_id": j_portal, "resume_id": resume_id, "note": "官网提交"},
    )
    assert portal_res.status_code == 200
    assert portal_res.json()["application"]["status"] == "APPLIED_MANUAL"
    assert portal_res.json()["job_stage"] == "APPLIED"

    # Editing APPLIED_MANUAL is rejected
    portal_app_id = portal_res.json()["application"]["id"]
    assert client.patch(f"/api/applications/{portal_app_id}", json={"subject": "X"}).status_code == 400


def test_email_presets_accounts_doctor_sync_reviews_and_settings(web_env, monkeypatch):
    client: TestClient = web_env["client"]

    # Presets detection
    presets = client.get("/api/email/presets", params={"address": "student@qq.com"})
    assert presets.status_code == 200
    assert presets.json()["detected"] == "qq"
    assert len(presets.json()["presets"]) >= 6

    # Setup email account; secret must never appear in API outputs
    secret_val = "top-secret-auth-code-1234"
    setup = client.post(
        "/api/email/accounts",
        json={
            "address": "student@qq.com",
            "secret": secret_val,
            "backend": "file",
            "is_default": True,
        },
    )
    assert setup.status_code == 200
    acct_id = setup.json()["id"]
    assert secret_val not in json.dumps(setup.json())

    accts = client.get("/api/email/accounts")
    assert accts.status_code == 200
    assert len(accts.json()["accounts"]) == 1
    assert secret_val not in json.dumps(accts.json())

    # Doctor checks real failure on unreachable host/port (monkeypatch to loopback closed port)
    client.post(
        "/api/email/accounts",
        json={
            "address": "local@example.com",
            "imap_host": "127.0.0.1",
            "imap_port": 1,
            "imap_security": "ssl",
            "smtp_host": "127.0.0.1",
            "smtp_port": 1,
            "smtp_security": "ssl",
            "secret": "local-secret",
            "backend": "file",
            "is_default": True,
        },
    )
    doc = client.post("/api/email/doctor", json={})
    assert doc.status_code == 200
    assert doc.json()["ok"] is False

    # Seed job & sync ambiguous email -> review queue -> resolve
    job_id = client.post(
        "/api/jobs/import",
        json={"jobs": [{"company": "美团", "title": "Java后端", "apply_email": "hr@meituan.com"}]},
    ).json()["job_ids"][0]

    inbound = EmailMessageDTO(
        provider="fake_web_mail",
        account_id=str(acct_id),
        provider_message_id="51",
        uid=51,
        uid_validity="1",
        rfc_message_id="<51@unknown.com>",
        sender=EmailAddress(name="Recruiter", address="notice@unknown-hr.com"),
        subject="面试邀请通知",
        text_body="您好，请参加面试。",
    )
    fake_sync_prov = _FakeWebProvider(inbound=[inbound])
    monkeypatch.setattr(web_env["email_svc"], "provider", lambda _acct_id=None: fake_sync_prov)

    sync_res = client.post("/api/email/sync", json={"account_id": acct_id, "limit": 20})
    assert sync_res.status_code == 200
    assert sync_res.json()["human_queue_count"] == 1

    reviews = client.get("/api/email/reviews", params={"status": "PENDING"})
    assert reviews.status_code == 200
    assert reviews.json()["count"] == 1
    rev_id = reviews.json()["reviews"][0]["id"]

    resolved = client.post(
        f"/api/email/reviews/{rev_id}/resolve",
        json={"action": "confirm", "job_id": job_id, "new_stage": "INTERVIEW"},
    )
    assert resolved.status_code == 200
    assert resolved.json()["updated_stage"] == "INTERVIEW"
    assert client.get("/api/email/reviews", params={"status": "PENDING"}).json()["count"] == 0

    # Settings
    s_get = client.get("/api/settings")
    assert s_get.status_code == 200
    s_put = client.put("/api/settings", json={"daily_send_limit": 25, "send_interval_seconds": 12.5})
    assert s_put.status_code == 200
    assert s_put.json()["daily_send_limit"] == 25
    assert s_put.json()["send_interval_seconds"] == 12.5

    # Summary reflects changes
    summary = client.get("/api/summary")
    assert summary.status_code == 200
    assert summary.json()["stages"]["INTERVIEW"] == 1
    assert summary.json()["daily_send"]["daily_limit"] == 25

    # Delete account
    del_acct = client.delete(f"/api/email/accounts/{acct_id}")
    assert del_acct.status_code == 200
