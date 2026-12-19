"""MCP server tests for OfferBomber v1.0 (14 tools, zero send tool).

- Protocol tests: real MCP stdio subprocess handshake + tools/list + tools/call.
- Toolkit tests: all 14 tools tested directly against an isolated DB.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import pymupdf
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from offerbomber.app import AppContext
from offerbomber.applications.email_provider import (
    BaseEmailProvider,
    EmailAddress,
    EmailMessageDTO,
)
from offerbomber.config import write_default_config
from offerbomber.integrations.mcp.toolkit import TOOL_NAMES, McpToolkit
from offerbomber.storage.base import run_migrations
from offerbomber.storage.models import Application, EmailAccount

ROOT = Path(__file__).resolve().parents[1]


def _make_pdf(path: Path, text: str = "Python FastAPI Go Distributed Systems 2026") -> Path:
    doc = pymupdf.open()
    page = doc.new_page()
    for idx, line in enumerate(text.splitlines()):
        page.insert_text((72, 72 + idx * 14), line, fontsize=10)
    doc.save(str(path))
    doc.close()
    return path


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class _FakeInboxProvider(BaseEmailProvider):
    name = "fake_imap"

    def __init__(self, messages: list[EmailMessageDTO]) -> None:
        super().__init__()
        self._messages = messages

    def is_authorized(self) -> bool:
        return True

    def list_messages(self, cursor=None, *, limit=50, folder=None):
        return list(self._messages)


# ---------------------------------------------------------------- fixtures


@pytest.fixture()
def toolkit(tmp_path: Path, monkeypatch) -> McpToolkit:
    monkeypatch.chdir(tmp_path)
    cfg_path = tmp_path / "config.yaml"
    write_default_config(cfg_path)
    ctx = AppContext.from_config(cfg_path)
    run_migrations(ctx.settings.storage.db_path)

    pdf = _make_pdf(tmp_path / "sample.pdf")
    tk = McpToolkit(ctx)
    tk._profile.update_profile(
        {
            "name": "林小满",
            "phone": "13800000000",
            "email": "lin@example.com",
            "school": "浙江大学",
            "major": "计算机科学与技术",
            "degree": "硕士",
            "graduation_year": "2026",
            "target_roles": ["后端工程师"],
            "target_cities": ["杭州", "上海"],
        }
    )
    tk._profile.add_resume(pdf, file_name="sample.pdf", label="后端主简历", tags=["Python", "Go"])
    yield tk
    ctx.close()


@pytest.fixture()
def stdio_config(tmp_path: Path) -> Path:
    """Isolated config + migrated 8-table DB for real stdio MCP subprocess tests."""
    import yaml

    raw = yaml.safe_load((ROOT / "config.example.yaml").read_text(encoding="utf-8"))
    db = tmp_path / "mcp_protocol.db"
    resumes_dir = tmp_path / "resumes"
    resumes_dir.mkdir(parents=True, exist_ok=True)
    raw["storage"]["db_path"] = str(db)
    raw["storage"]["resumes_dir"] = str(resumes_dir)
    cfg = tmp_path / "config.yaml"
    cfg.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")

    run_migrations(db)
    return cfg


def _extract_json(call_result) -> dict:
    text = "".join(
        c.text for c in call_result.content if getattr(c, "type", "") == "text"
    )
    return json.loads(text)


# ---------------------------------------------------------------- protocol level


@pytest.mark.asyncio
async def test_real_stdio_protocol_handshake_exact_14_tools_and_calls(stdio_config: Path, tmp_path: Path):
    """Real MCP stdio subprocess: handshake + exact 14 tools + tools/call end-to-end."""
    pdf_path = _make_pdf(tmp_path / "stdio_resume.pdf", "Stdio Python Go Backend Resume 2026")
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "offerbomber.integrations.mcp.server"],
        env={
            **os.environ,
            "PYTHONPATH": str(ROOT / "src"),
            "OFFERBOMBER_MCP_CONFIG": str(stdio_config),
        },
        cwd=str(tmp_path),
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            init = await session.initialize()
            assert init.serverInfo.name == "offerbomber"

            tools_resp = await session.list_tools()
            tool_names = [t.name for t in tools_resp.tools]
            assert len(tool_names) == 14
            assert set(tool_names) == set(TOOL_NAMES)
            # Confirm no send tool is exposed
            assert all("send" not in name for name in tool_names)

            # 1. update_profile
            upd_prof = _extract_json(
                await session.call_tool(
                    "update_profile",
                    {
                        "name": "陈同学",
                        "school": "复旦大学",
                        "target_roles": ["后端实习生"],
                        "target_cities": ["上海", "北京"],
                    },
                )
            )
            assert upd_prof["ok"] is True
            assert upd_prof["profile"]["name"] == "陈同学"
            assert upd_prof["profile"]["target_cities"] == ["上海", "北京"]

            # 2. add_resume
            added_res = _extract_json(
                await session.call_tool(
                    "add_resume",
                    {
                        "file_path": str(pdf_path),
                        "label": "后端主简历",
                        "tags": ["Python", "Go"],
                        "is_default": True,
                    },
                )
            )
            assert added_res["ok"] is True
            assert added_res["resume"]["label"] == "后端主简历"
            assert "Backend" in added_res["resume"]["extracted_text"]

            # 3. get_profile_and_resumes
            prof = _extract_json(await session.call_tool("get_profile_and_resumes", {}))
            assert prof["ok"] is True
            assert prof["profile"]["name"] == "陈同学"
            assert len(prof["resumes"]) == 1

            # 2. import_jobs
            imp = _extract_json(
                await session.call_tool(
                    "import_jobs",
                    {
                        "jobs": [
                            {
                                "company": "字节跳动",
                                "title": "Go 后端实习生",
                                "location": "北京",
                                "apply_email": "hr@bytedance.com",
                                "description": "高并发分布式系统研发",
                            }
                        ]
                    },
                )
            )
            assert imp["ok"] is True and imp["created"] == 1
            job_id = imp["job_ids"][0]

            # 3. list_jobs
            listed = _extract_json(await session.call_tool("list_jobs", {"query": "字节"}))
            assert listed["ok"] is True and listed["total"] == 1

            # update_job_fields
            patched = _extract_json(
                await session.call_tool(
                    "update_job_fields",
                    {"job_id": job_id, "notes": "优先投递", "apply_url": "https://jobs.bytedance.com/1"},
                )
            )
            assert patched["ok"] is True
            assert patched["job"]["notes"] == "优先投递"
            assert patched["job"]["channel"] == "both"

            # 4. update_job_matches
            matched = _extract_json(
                await session.call_tool(
                    "update_job_matches",
                    {
                        "matches": [
                            {
                                "job_id": job_id,
                                "match_score": 90.0,
                                "match_reason": "Go 后端经验匹配",
                            }
                        ]
                    },
                )
            )
            assert matched["ok"] is True and matched["updated"] == 1

            # 5. update_job_stage
            staged = _extract_json(
                await session.call_tool(
                    "update_job_stage",
                    {"job_ids": [job_id], "stage": "SHORTLISTED", "note": "精选岗位"},
                )
            )
            assert staged["ok"] is True and staged["updated"] == 1

            # 6. create_application_drafts
            drafted = _extract_json(
                await session.call_tool(
                    "create_application_drafts",
                    {
                        "drafts": [
                            {
                                "job_id": job_id,
                                "recipient_email": "hr@bytedance.com",
                                "recipient_evidence": "JD原文指定 hr@bytedance.com",
                                "subject": "林小满-Go后端实习生",
                                "body": "您好，请查收附件简历。",
                            }
                        ]
                    },
                )
            )
            assert drafted["ok"] is True and drafted["created_or_updated"] == 1

            # mark_portal_applied on a second portal job
            portal_imp = _extract_json(
                await session.call_tool(
                    "import_jobs",
                    {
                        "jobs": [
                            {
                                "company": "美团",
                                "title": "算法实习生",
                                "location": "上海",
                                "apply_url": "https://zhaopin.meituan.com/1",
                            }
                        ]
                    },
                )
            )
            portal_job_id = portal_imp["job_ids"][0]
            portal_done = _extract_json(
                await session.call_tool(
                    "mark_portal_applied",
                    {"job_id": portal_job_id, "note": "官网已提交"},
                )
            )
            assert portal_done["ok"] is True
            assert portal_done["job_stage"] == "APPLIED"

            # 7. list_applications
            apps = _extract_json(
                await session.call_tool("list_applications", {"status": "DRAFT"})
            )
            assert apps["ok"] is True and apps["count"] == 1

            # 8. sync_inbox (no account configured -> clean JSON error without breaking stdio framing)
            sync_err = _extract_json(await session.call_tool("sync_inbox", {}))
            assert sync_err["ok"] is False and sync_err["error"] == "no_email_account"

            # 9. resolve_email_review (missing ID -> clean JSON error)
            rev_err = _extract_json(
                await session.call_tool(
                    "resolve_email_review", {"email_message_id": 9999, "action": "ignore"}
                )
            )
            assert rev_err["ok"] is False and rev_err["error"] == "email_not_found"

            # 10. get_dashboard_summary
            summary = _extract_json(await session.call_tool("get_dashboard_summary", {}))
            assert summary["ok"] is True
            assert summary["stages"]["SHORTLISTED"] == 1
            assert summary["pending_drafts"] == 1
            assert summary["daily_send"]["daily_limit"] == 30


@pytest.mark.asyncio
async def test_mcp_all_14_tools_have_valid_input_schemas(stdio_config: Path, tmp_path: Path):
    """Every tool must declare a JSON Schema object contract with expected parameters."""
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "offerbomber.integrations.mcp.server"],
        env={
            **os.environ,
            "PYTHONPATH": str(ROOT / "src"),
            "OFFERBOMBER_MCP_CONFIG": str(stdio_config),
        },
        cwd=str(tmp_path),
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            tools_resp = await session.list_tools()
            by_name = {t.name: t for t in tools_resp.tools}
            assert set(by_name) == set(TOOL_NAMES)

            for name, tool in by_name.items():
                assert tool.inputSchema["type"] == "object", f"{name} schema not object"
                assert "properties" in tool.inputSchema

            assert "file_path" in by_name["add_resume"].inputSchema.get("required", [])
            assert "job_id" in by_name["update_job_fields"].inputSchema.get("required", [])
            assert "job_id" in by_name["mark_portal_applied"].inputSchema.get("required", [])
            assert "matches" in by_name["update_job_matches"].inputSchema.get("required", [])
            assert "job_ids" in by_name["update_job_stage"].inputSchema.get("required", [])
            assert "stage" in by_name["update_job_stage"].inputSchema.get("required", [])
            assert "drafts" in by_name["create_application_drafts"].inputSchema.get("required", [])
            assert "email_message_id" in by_name["resolve_email_review"].inputSchema.get("required", [])
            assert "action" in by_name["resolve_email_review"].inputSchema.get("required", [])


# ---------------------------------------------------------------- toolkit level


def test_toolkit_profile_and_resumes(toolkit: McpToolkit, tmp_path: Path):
    full = toolkit.get_profile_and_resumes(include_resume_text=True)
    assert full["ok"] is True
    assert full["profile"]["name"] == "林小满"
    assert len(full["resumes"]) == 1
    assert "FastAPI" in full["resumes"][0]["extracted_text"]

    compact = toolkit.get_profile_and_resumes(include_resume_text=False)
    assert compact["ok"] is True
    assert "extracted_text" not in compact["resumes"][0]

    upd = toolkit.update_profile(
        target_cities=["北京", "深圳"],
        links={"github": "https://github.com/linxm"},
    )
    assert upd["ok"] is True
    assert upd["profile"]["name"] == "林小满"
    assert upd["profile"]["target_cities"] == ["北京", "深圳"]
    assert upd["profile"]["links"] == {"github": "https://github.com/linxm"}

    pdf2 = _make_pdf(tmp_path / "algo_cv.pdf", "PyTorch LLM Training Intern 2026")
    added = toolkit.add_resume(str(pdf2), label="算法实习版", tags=["PyTorch"], is_default=True)
    assert added["ok"] is True
    assert added["resume"]["label"] == "算法实习版"
    assert added["resume"]["is_default"] is True

    bad_missing = toolkit.add_resume(str(tmp_path / "missing.pdf"))
    assert bad_missing["ok"] is False and bad_missing["error"] == "not_found"

    txt_file = tmp_path / "not_pdf.txt"
    txt_file.write_text("hello", encoding="utf-8")
    bad_ext = toolkit.add_resume(str(txt_file))
    assert bad_ext["ok"] is False and bad_ext["error"] == "invalid_input"


def test_toolkit_import_list_match_stage_and_drafts(toolkit: McpToolkit, tmp_path: Path):
    # Import via file_path and raw_text
    csv_file = tmp_path / "jobs.csv"
    csv_file.write_text(
        "公司,岗位,城市,投递邮箱,岗位描述\n"
        "小红书,后端实习生,上海,hr@xiaohongshu.com,Python 微服务开发\n",
        encoding="utf-8-sig",
    )
    res_file = toolkit.import_jobs(file_path=str(csv_file), source_type="csv")
    assert res_file["ok"] is True and res_file["created"] == 1

    res_text = toolkit.import_jobs(
        raw_text="公司: 米哈游\n岗位: 客户端实习生\n链接: https://jobs.mihoyo.com/1\n",
        source_type="text",
    )
    assert res_text["ok"] is True and res_text["created"] == 1

    missing = toolkit.import_jobs(file_path=str(tmp_path / "nope.json"))
    assert missing["ok"] is False and missing["error"] == "file_not_found"

    # update_job_fields & mark_portal_applied
    jobs_res = toolkit.list_jobs(query="米哈游")
    mihoyo_id = jobs_res["jobs"][0]["id"]
    upd_job = toolkit.update_job_fields(mihoyo_id, notes="二次元大厂", location="上海")
    assert upd_job["ok"] is True and upd_job["job"]["notes"] == "二次元大厂"
    marked = toolkit.mark_portal_applied(mihoyo_id, note="官网投递完成")
    assert marked["ok"] is True and marked["job_stage"] == "APPLIED"

    empty = toolkit.import_jobs()
    assert empty["ok"] is False and empty["error"] == "missing_input"

    listed = toolkit.list_jobs(channel="email", location="上海")
    assert listed["total"] == 1
    j_email = listed["jobs"][0]["id"]

    resume_id = toolkit.get_profile_and_resumes(include_resume_text=False)["resumes"][0]["id"]
    m_res = toolkit.update_job_matches(
        [
            {
                "job_id": j_email,
                "match_score": 88.0,
                "match_reason": "匹配后端能力",
                "recommended_resume_id": resume_id,
            }
        ]
    )
    assert m_res["updated"] == 1

    s_res = toolkit.update_job_stage([j_email], "SHORTLISTED", note="加入清单")
    assert s_res["ok"] is True and s_res["updated"] == 1

    # Draft requires recipient_evidence
    bad_draft = toolkit.create_application_drafts(
        [
            {
                "job_id": j_email,
                "recipient_email": "hr@xiaohongshu.com",
                "recipient_evidence": "",
                "subject": "S",
                "body": "B",
            }
        ]
    )
    assert bad_draft["created_or_updated"] == 0

    good_draft = toolkit.create_application_drafts(
        [
            {
                "job_id": j_email,
                "recipient_email": "hr@xiaohongshu.com",
                "recipient_evidence": "CSV导入指定邮箱 hr@xiaohongshu.com",
                "subject": "林小满-后端实习生",
                "body": "您好，附件是我的简历。",
            }
        ]
    )
    assert good_draft["created_or_updated"] == 1

    apps = toolkit.list_applications(job_id=j_email)
    assert apps["ok"] is True and apps["count"] == 1
    assert apps["applications"][0]["status"] == "DRAFT"


def test_toolkit_sync_inbox_resolve_review_and_summary(toolkit: McpToolkit, monkeypatch):
    imp = toolkit.import_jobs(
        [
            {
                "company": "阿里云",
                "title": "后端开发工程师",
                "apply_email": "hr@aliyun.com",
            }
        ]
    )
    job_id = imp["job_ids"][0]
    toolkit.update_job_stage([job_id], "APPLIED")

    with toolkit.ctx.session() as s:
        acct = EmailAccount(
            address="lin@qq.com",
            preset="qq",
            imap_host="imap.qq.com",
            smtp_host="smtp.qq.com",
            credential_ref="OFFERBOMBER_QQ_CREDENTIAL",
            is_default=True,
        )
        s.add(acct)
        s.flush()
        s.add(
            Application(
                job_id=job_id,
                channel="email",
                email_account_id=acct.id,
                recipient_email="hr@aliyun.com",
                recipient_evidence="JD",
                subject="应聘后端",
                body="正文",
                status="SENT",
                message_id="out-ali@qq.com",
                sent_at=_now(),
            )
        )
        s.commit()
        acct_id = acct.id

    # Inject one ambiguous/unmatched email that goes to human review queue
    unmatched = EmailMessageDTO(
        provider="fake_imap",
        account_id=str(acct_id),
        provider_message_id="101",
        uid=101,
        uid_validity="1",
        rfc_message_id="<reply-101@unknown.com>",
        sender=EmailAddress(name="Recruiter", address="hr@unknown.com"),
        subject="面试邀请通知",
        text_body="请参加一面。",
    )
    monkeypatch.setattr(
        toolkit._email,
        "provider",
        lambda _aid=None: _FakeInboxProvider([unmatched]),
    )

    sync_res = toolkit.sync_inbox(account_id=acct_id, limit=20)
    assert sync_res["ok"] is True
    assert sync_res["new"] == 1
    assert sync_res["human_queue_count"] == 1
    msg_id = sync_res["human_queue"][0]["email_message_id"]

    summary_before = toolkit.get_dashboard_summary()
    assert summary_before["ok"] is True
    assert summary_before["pending_email_reviews"] == 1
    assert summary_before["email_configured"] is True

    resolved = toolkit.resolve_email_review(
        msg_id, "confirm", job_id=job_id, new_stage="INTERVIEW"
    )
    assert resolved["ok"] is True
    assert resolved["review_status"] == "CONFIRMED"
    assert resolved["updated_stage"] == "INTERVIEW"

    summary_after = toolkit.get_dashboard_summary()
    assert summary_after["pending_email_reviews"] == 0
    assert summary_after["stages"]["INTERVIEW"] == 1
