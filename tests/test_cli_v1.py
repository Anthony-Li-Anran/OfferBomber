"""End-to-end tests for the streamlined 7-group OfferBomber v1.0 CLI."""

from __future__ import annotations

import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import types
from pathlib import Path

import pymupdf
from typer.testing import CliRunner

from offerbomber.applications.email_provider import ImapSmtpProvider, SentMessage
from offerbomber.cli import app
from offerbomber.storage.base import make_engine
from offerbomber.storage.models import AppSetting, UserProfile

runner = CliRunner()

EXPECTED_CLI_GROUPS = {"init", "ui", "resume", "jobs", "apply", "email", "mcp"}
EXPECTED_8_TABLES = {
    "user_profile",
    "resumes",
    "jobs",
    "applications",
    "email_accounts",
    "email_messages",
    "status_events",
    "app_settings",
}


def _make_pdf(path: Path, text: str = "Backend Python Go Engineer Experience 2026") -> Path:
    doc = pymupdf.open()
    page = doc.new_page()
    for idx, line in enumerate(text.splitlines()):
        page.insert_text((72, 72 + idx * 14), line, fontsize=10)
    doc.save(str(path))
    doc.close()
    return path


def _parse_json_stdout(result) -> dict:
    assert "\x1b[" not in result.stdout, f"unexpected ANSI escape in --json output: {result.stdout!r}"
    return json.loads(result.stdout)


def test_help_exposes_strictly_7_command_groups():
    res = runner.invoke(app, ["--help"])
    assert res.exit_code == 0

    # Extract command names listed under Typer's Commands box (strip ANSI codes in CI)
    clean_stdout = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", res.stdout)
    commands_section = clean_stdout.split("Commands", 1)[-1]
    found = set(re.findall(r"^\s*[│|]?\s*([a-z][a-z0-9\-]*)\s{2,}", commands_section, re.MULTILINE))
    assert found == EXPECTED_CLI_GROUPS

    for legacy in ("profile", "experience", "fact", "search", "model", "campaign", "agent", "doctor", "discover"):
        assert legacy not in found

    for group in ("resume", "jobs", "apply", "email", "mcp"):
        sub_res = runner.invoke(app, [group, "--help"])
        assert sub_res.exit_code == 0


def test_init_works_from_outside_repo_and_seeds_defaults(tmp_path: Path, monkeypatch):
    work_dir = tmp_path / "outside_workspace"
    work_dir.mkdir()
    monkeypatch.chdir(work_dir)

    res = runner.invoke(app, ["init", "--json"])
    assert res.exit_code == 0, res.stdout + res.stderr
    payload = _parse_json_stdout(res)
    assert payload["ok"] is True
    assert Path(payload["config_path"]).is_file()
    assert Path(payload["db_path"]).is_file()
    assert Path(payload["resumes_dir"]).is_dir()
    assert EXPECTED_8_TABLES.issubset(set(payload["tables"]))

    # Verify seeded user_profile and app_settings
    engine = make_engine(payload["db_path"])
    try:
        from sqlalchemy.orm import sessionmaker

        Session = sessionmaker(bind=engine)
        with Session() as s:
            profile = s.get(UserProfile, 1)
            assert profile is not None
            limit = s.get(AppSetting, "daily_send_limit")
            interval = s.get(AppSetting, "send_interval_seconds")
            assert limit is not None and limit.value == "30"
            assert interval is not None and float(interval.value) == 8.0
    finally:
        engine.dispose()

    # Re-running without --force fails cleanly with JSON error
    dup = runner.invoke(app, ["init", "--json"])
    assert dup.exit_code != 0
    dup_payload = _parse_json_stdout(dup)
    assert dup_payload["ok"] is False
    assert dup_payload["error"] == "config_exists"

    # With --force succeeds
    forced = runner.invoke(app, ["init", "--force", "--json"])
    assert forced.exit_code == 0
    assert _parse_json_stdout(forced)["ok"] is True


def test_init_subprocess_from_temp_directory(tmp_path: Path):
    """Verify real `python -m offerbomber init --json` works outside repo root."""
    repo_root = Path(__file__).resolve().parents[1]
    env = {
        **os.environ,
        "PYTHONPATH": str(repo_root / "src"),
        "PYTHONIOENCODING": "utf-8",
    }
    proc = subprocess.run(
        [sys.executable, "-m", "offerbomber", "init", "--json"],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert EXPECTED_8_TABLES.issubset(set(payload["tables"]))


def test_resume_cli_add_list_show_default_delete(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["init", "--json"]).exit_code == 0

    pdf1 = _make_pdf(tmp_path / "backend.pdf", "Backend Python FastAPI Resume 2026")
    pdf2 = _make_pdf(tmp_path / "algo.pdf", "Algorithm PyTorch Transformer Resume 2026")

    r1 = runner.invoke(
        app,
        ["resume", "add", str(pdf1), "--label", "后端版", "--tags", "Python,后端", "--json"],
    )
    assert r1.exit_code == 0, r1.stdout
    p1 = _parse_json_stdout(r1)
    assert p1["ok"] is True
    assert p1["resume"]["label"] == "后端版"
    assert p1["resume"]["tags"] == ["Python", "后端"]
    assert p1["resume"]["is_default"] is True
    id1 = p1["resume"]["id"]

    r2 = runner.invoke(
        app,
        ["resume", "add", str(pdf2), "--label", "算法版", "--default", "--json"],
    )
    assert r2.exit_code == 0
    p2 = _parse_json_stdout(r2)
    assert p2["resume"]["is_default"] is True
    id2 = p2["resume"]["id"]

    listed = runner.invoke(app, ["resume", "list", "--json"])
    assert listed.exit_code == 0
    lp = _parse_json_stdout(listed)
    assert lp["ok"] is True and lp["count"] == 2

    shown = runner.invoke(app, ["resume", "show", str(id1), "--json"])
    assert shown.exit_code == 0
    assert "FastAPI" in _parse_json_stdout(shown)["resume"]["extracted_text"]

    set_def = runner.invoke(app, ["resume", "set-default", str(id1), "--json"])
    assert set_def.exit_code == 0
    assert _parse_json_stdout(set_def)["resume"]["is_default"] is True

    deleted = runner.invoke(app, ["resume", "delete", str(id2), "--json"])
    assert deleted.exit_code == 0
    assert _parse_json_stdout(deleted)["deleted"] is True

    bad_show = runner.invoke(app, ["resume", "show", "9999", "--json"])
    assert bad_show.exit_code != 0
    assert _parse_json_stdout(bad_show)["error"] == "not_found"


def test_resume_profile_cli_read_and_update(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["init", "--json"]).exit_code == 0

    # Read empty profile
    initial = runner.invoke(app, ["resume", "profile", "--json"])
    assert initial.exit_code == 0, initial.stdout
    init_payload = _parse_json_stdout(initial)
    assert init_payload["ok"] is True
    assert init_payload["profile"]["name"] == ""

    # Update via flags
    upd = runner.invoke(
        app,
        [
            "resume", "profile",
            "--name", "张三",
            "--phone", "13900000000",
            "--email", "zhangsan@example.com",
            "--school", "清华大学",
            "--major", "软件工程",
            "--degree", "硕士",
            "--graduation-year", "2026",
            "--roles", "后端开发实习生,AI工程实习生",
            "--cities", "北京,上海",
            "--self-intro", "熟悉 Python/Go 后端开发",
            "--links", '{"github": "https://github.com/zhangsan"}',
            "--json",
        ],
    )
    assert upd.exit_code == 0, upd.stdout
    upd_payload = _parse_json_stdout(upd)
    assert upd_payload["ok"] is True
    prof = upd_payload["profile"]
    assert prof["name"] == "张三"
    assert prof["target_roles"] == ["后端开发实习生", "AI工程实习生"]
    assert prof["target_cities"] == ["北京", "上海"]
    assert prof["links"] == {"github": "https://github.com/zhangsan"}

    # Update via --file overlaid by a flag
    profile_file = tmp_path / "profile.json"
    profile_file.write_text(
        json.dumps(
            {
                "school": "北京大学",
                "target_cities": ["杭州", "深圳"],
                "self_intro": "来自文件",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    upd_file = runner.invoke(
        app,
        ["resume", "profile", "--file", str(profile_file), "--self-intro", "命令行覆盖", "--json"],
    )
    assert upd_file.exit_code == 0, upd_file.stdout
    file_prof = _parse_json_stdout(upd_file)["profile"]
    assert file_prof["school"] == "北京大学"
    assert file_prof["target_cities"] == ["杭州", "深圳"]
    assert file_prof["self_intro"] == "命令行覆盖"
    assert file_prof["name"] == "张三"

    # Invalid links JSON fails cleanly
    bad = runner.invoke(app, ["resume", "profile", "--links", "not-json", "--json"])
    assert bad.exit_code != 0
    assert _parse_json_stdout(bad)["error"] == "invalid_input"


def test_jobs_cli_import_list_show_score_stage(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["init", "--json"]).exit_code == 0

    pdf = _make_pdf(tmp_path / "cv.pdf")
    resume_id = _parse_json_stdout(
        runner.invoke(app, ["resume", "add", str(pdf), "--label", "主简历", "--json"])
    )["resume"]["id"]

    jobs_file = tmp_path / "jobs.json"
    jobs_file.write_text(
        json.dumps(
            [
                {
                    "company": "字节跳动",
                    "title": "后端开发实习生",
                    "location": "北京",
                    "apply_email": "hr@bytedance.com",
                    "apply_url": "https://jobs.bytedance.com/1",
                    "description": "负责 Go/Python 后端服务开发",
                },
                {
                    "company": "腾讯",
                    "title": "前端开发实习生",
                    "location": "深圳",
                    "apply_url": "https://careers.tencent.com/2",
                    "description": "负责 TypeScript 前端开发",
                },
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    imp = runner.invoke(app, ["jobs", "import", str(jobs_file), "--source-type", "json", "--json"])
    assert imp.exit_code == 0, imp.stdout
    imp_payload = _parse_json_stdout(imp)
    assert imp_payload["ok"] is True and imp_payload["created"] == 2
    j1, j2 = imp_payload["job_ids"]

    # Score via flags and via --file
    s1 = runner.invoke(
        app,
        [
            "jobs", "score",
            "--job-id", str(j1),
            "--score", "91.5",
            "--reason", "Python 后端高度匹配",
            "--resume-id", str(resume_id),
            "--json",
        ],
    )
    assert s1.exit_code == 0
    assert _parse_json_stdout(s1)["updated"] == 1

    score_file = tmp_path / "scores.json"
    score_file.write_text(
        json.dumps([{"job_id": j2, "match_score": 60.0, "match_reason": "方向一般"}]),
        encoding="utf-8",
    )
    s2 = runner.invoke(app, ["jobs", "score", "--file", str(score_file), "--json"])
    assert s2.exit_code == 0
    assert _parse_json_stdout(s2)["updated"] == 1

    # Filter list
    filtered = runner.invoke(
        app,
        ["jobs", "list", "--channel", "both", "--location", "北京", "--min-score", "80", "--q", "字节", "--json"],
    )
    assert filtered.exit_code == 0
    fp = _parse_json_stdout(filtered)
    assert fp["total"] == 1
    assert fp["jobs"][0]["id"] == j1

    # Stage transition
    staged = runner.invoke(
        app,
        ["jobs", "stage", str(j1), str(j2), "--to", "SHORTLISTED", "--note", "入选清单", "--json"],
    )
    assert staged.exit_code == 0
    assert _parse_json_stdout(staged)["updated"] == 2

    shown = runner.invoke(app, ["jobs", "show", str(j1), "--json"])
    assert shown.exit_code == 0
    sp = _parse_json_stdout(shown)
    assert sp["job"]["stage"] == "SHORTLISTED"
    assert len(sp["events"]) == 2


def test_apply_cli_confirmation_gate_approve_send_and_portal(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert runner.invoke(app, ["init", "--json"]).exit_code == 0

    pdf = _make_pdf(tmp_path / "cv.pdf")
    resume_id = _parse_json_stdout(
        runner.invoke(app, ["resume", "add", str(pdf), "--label", "主简历", "--json"])
    )["resume"]["id"]

    jobs_file = tmp_path / "jobs.json"
    jobs_file.write_text(
        json.dumps(
            [
                {"company": "公司A", "title": "后端工程师", "apply_email": "hr1@compa.com"},
                {"company": "公司B", "title": "全栈工程师", "apply_email": "hr2@compb.com"},
                {"company": "公司C", "title": "客户端实习", "apply_url": "https://compc.com/jobs/1"},
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    j1, j2, j3 = _parse_json_stdout(runner.invoke(app, ["jobs", "import", str(jobs_file), "--json"]))["job_ids"]

    # Setup email account (avoiding keyring)
    monkeypatch.setattr(
        "offerbomber.applications.email_provider.CredentialStore.keyring_available",
        lambda self: False,
    )
    setup_res = runner.invoke(
        app,
        [
            "email", "setup",
            "--address", "me@qq.com",
            "--auth-code", "secret-auth-123",
            "--backend", "file",
            "--non-interactive",
            "--json",
        ],
    )
    assert setup_res.exit_code == 0, setup_res.stdout

    # Create draft 1 via flags, draft 2 via --file
    d1_res = runner.invoke(
        app,
        [
            "apply", "draft",
            "--job-id", str(j1),
            "--to", "hr1@compa.com",
            "--evidence", "JD原文指定 hr1@compa.com",
            "--subject", "应聘后端工程师",
            "--body", "您好，请查收附件简历。",
            "--resume-id", str(resume_id),
            "--json",
        ],
    )
    assert d1_res.exit_code == 0
    app1 = _parse_json_stdout(d1_res)["application_ids"][0]

    drafts_file = tmp_path / "drafts.json"
    drafts_file.write_text(
        json.dumps(
            [
                {
                    "job_id": j2,
                    "recipient_email": "hr2@compb.com",
                    "recipient_evidence": "官网招聘页 hr2@compb.com",
                    "subject": "应聘全栈工程师",
                    "body": "您好，附件是我的简历。",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    d2_res = runner.invoke(app, ["apply", "draft", "--file", str(drafts_file), "--json"])
    assert d2_res.exit_code == 0
    app2 = _parse_json_stdout(d2_res)["application_ids"][0]
    assert app2 != app1

    listed = runner.invoke(app, ["apply", "list", "--status", "DRAFT", "--json"])
    assert listed.exit_code == 0
    assert _parse_json_stdout(listed)["count"] == 2

    # 1. Without --yes in --json mode -> refuses with confirmation_required and leaves DRAFT untouched
    blocked = runner.invoke(app, ["apply", "send", "--all-drafts", "--json"])
    assert blocked.exit_code != 0
    bp = _parse_json_stdout(blocked)
    assert bp["ok"] is False
    assert bp["error"] == "confirmation_required"
    assert _parse_json_stdout(runner.invoke(app, ["apply", "list", "--status", "DRAFT", "--json"]))["count"] == 2

    # 2. Non-interactive without --yes and without --json -> refuses with nonzero exit
    blocked_text = runner.invoke(app, ["apply", "send", "--ids", str(app1)])
    assert blocked_text.exit_code != 0

    # 3. --ids on unapproved DRAFT with --yes but WITHOUT --approve -> rejected
    unapproved = runner.invoke(app, ["apply", "send", "--ids", str(app1), "--yes", "--json"])
    assert unapproved.exit_code != 0
    assert _parse_json_stdout(unapproved)["error"] == "unapproved_applications"

    # Mock ImapSmtpProvider.send and reduce send_interval_seconds to 0 for fast test
    engine = make_engine(tmp_path / ".offerbomber" / "offerbomber.db")
    try:
        from sqlalchemy.orm import sessionmaker

        Session = sessionmaker(bind=engine)
        with Session() as s:
            row = s.get(AppSetting, "send_interval_seconds")
            row.value = "0"
            s.commit()
    finally:
        engine.dispose()

    sent_calls: list[str] = []

    def fake_send(self, message, idempotency_key):
        sent_calls.append(message.to)
        return SentMessage(
            provider_message_id=f"msg-{len(sent_calls)}",
            rfc_message_id=message.rfc_message_id or f"<m{len(sent_calls)}@qq.com>",
        )

    monkeypatch.setattr(ImapSmtpProvider, "send", fake_send)

    # 4. --ids with --approve and --yes -> approves and sends app1
    send1 = runner.invoke(
        app, ["apply", "send", "--ids", str(app1), "--approve", "--yes", "--json"]
    )
    assert send1.exit_code == 0, send1.stdout
    s1p = _parse_json_stdout(send1)
    assert s1p["ok"] is True and s1p["sent"] == 1
    assert sent_calls == ["hr1@compa.com"]

    # 5. --all-drafts with --yes -> approves remaining DRAFT (app2) and sends
    send2 = runner.invoke(app, ["apply", "send", "--all-drafts", "--yes", "--json"])
    assert send2.exit_code == 0, send2.stdout
    s2p = _parse_json_stdout(send2)
    assert s2p["ok"] is True and s2p["sent"] == 1
    assert sent_calls == ["hr1@compa.com", "hr2@compb.com"]

    # 6. mark-portal
    portal_res = runner.invoke(
        app, ["apply", "mark-portal", str(j3), "--resume-id", str(resume_id), "--note", "官网投递完成", "--json"]
    )
    assert portal_res.exit_code == 0
    pp = _parse_json_stdout(portal_res)
    assert pp["ok"] is True
    assert pp["application"]["status"] == "APPLIED_MANUAL"
    assert pp["job_stage"] == "APPLIED"


def test_email_cli_setup_secret_safety_doctor_sync_disconnect(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert runner.invoke(app, ["init", "--json"]).exit_code == 0

    monkeypatch.setattr(
        "offerbomber.applications.email_provider.CredentialStore.keyring_available",
        lambda self: False,
    )

    secret_val = "ULTRA_SECRET_AUTH_CODE_9988"
    setup_res = runner.invoke(
        app,
        [
            "email", "setup",
            "--address", "user@163.com",
            "--auth-code", secret_val,
            "--backend", "auto",
            "--imap-host", "127.0.0.1",
            "--imap-port", "1",
            "--smtp-host", "127.0.0.1",
            "--smtp-port", "1",
            "--non-interactive",
            "--json",
        ],
    )
    assert setup_res.exit_code == 0, setup_res.stdout
    sp = _parse_json_stdout(setup_res)
    assert sp["ok"] is True
    assert sp["preset"] == "163"
    assert sp["credential_backend"] == "file"
    acct_id = sp["id"]

    # Secret MUST NOT appear in stdout, config.yaml, or SQLite DB
    assert secret_val not in setup_res.stdout
    assert secret_val not in (tmp_path / "config.yaml").read_text(encoding="utf-8")
    conn = sqlite3.connect(tmp_path / ".offerbomber" / "offerbomber.db")
    try:
        rows = conn.execute("SELECT * FROM email_accounts").fetchall()
        assert secret_val not in json.dumps(rows)
    finally:
        conn.close()

    listed = runner.invoke(app, ["email", "list", "--json"])
    assert listed.exit_code == 0
    lp = _parse_json_stdout(listed)
    assert lp["count"] == 1
    assert secret_val not in listed.stdout

    # doctor against unreachable port 1 fails explicitly with valid JSON
    doc = runner.invoke(app, ["email", "doctor", "--account-id", str(acct_id), "--json"])
    assert doc.exit_code != 0
    dp = _parse_json_stdout(doc)
    assert dp["ok"] is False
    assert dp["imap_ok"] is False and dp["smtp_ok"] is False

    # sync delegates to EmailService.sync_inbox cleanly
    monkeypatch.setattr(
        "offerbomber.applications.email_service.EmailService.sync_inbox",
        lambda self, account_id=None, limit=50: {
            "ok": True,
            "received": 1,
            "new": 1,
            "duplicates": 0,
            "associated": 1,
            "human_queue_count": 0,
            "human_queue": [],
        },
    )
    synced = runner.invoke(app, ["email", "sync", "--account-id", str(acct_id), "--limit", "10", "--json"])
    assert synced.exit_code == 0
    assert _parse_json_stdout(synced)["associated"] == 1

    # disconnect
    disc = runner.invoke(app, ["email", "disconnect", str(acct_id), "--json"])
    assert disc.exit_code == 0
    assert _parse_json_stdout(disc)["ok"] is True
    assert _parse_json_stdout(runner.invoke(app, ["email", "list", "--json"]))["count"] == 0


def test_ui_and_mcp_serve_commands(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["init", "--json"]).exit_code == 0

    captured: dict[str, object] = {}
    fake_web_mod = types.ModuleType("offerbomber.web.server")
    fake_web_pkg = types.ModuleType("offerbomber.web")

    def fake_create_web_app(ctx):
        captured["ctx"] = ctx
        return "FAKE_ASGI_APP"

    fake_web_mod.create_web_app = fake_create_web_app
    monkeypatch.setitem(sys.modules, "offerbomber.web", fake_web_pkg)
    monkeypatch.setitem(sys.modules, "offerbomber.web.server", fake_web_mod)
    monkeypatch.setattr(
        "uvicorn.run",
        lambda web_app, host, port: captured.update({"app": web_app, "host": host, "port": port}),
    )
    opened: list[str] = []
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url))

    ui_res = runner.invoke(app, ["ui", "--no-browser"])
    assert ui_res.exit_code == 0, ui_res.stdout
    assert captured["app"] == "FAKE_ASGI_APP"
    assert captured["host"] == "127.0.0.1"
    assert isinstance(captured["port"], int) and 1 <= captured["port"] <= 65535
    assert opened == []

    mcp_called: dict[str, object] = {}
    monkeypatch.setattr(
        "offerbomber.integrations.mcp.server.main",
        lambda config_path=None: mcp_called.update({"config_path": config_path}),
    )
    cfg_path = tmp_path / "config.yaml"
    mcp_res = runner.invoke(app, ["mcp", "serve", "--config", str(cfg_path)])
    assert mcp_res.exit_code == 0
    assert mcp_called["config_path"] == cfg_path


def test_init_with_explicit_config_resolves_storage_against_config_dir(tmp_path: Path, monkeypatch):
    """Relative db_path/resumes_dir must resolve against config.yaml's parent dir, not cwd."""
    other_cwd = tmp_path / "unrelated_cwd"
    target_dir = tmp_path / "project_dir"
    other_cwd.mkdir()
    target_dir.mkdir()
    monkeypatch.chdir(other_cwd)

    cfg_path = target_dir / "config.yaml"
    res = runner.invoke(app, ["init", "--config", str(cfg_path), "--json"])
    assert res.exit_code == 0, res.stdout
    payload = _parse_json_stdout(res)

    expected_db = (target_dir / ".offerbomber" / "offerbomber.db").resolve()
    expected_resumes = (target_dir / ".offerbomber" / "resumes").resolve()
    assert Path(payload["db_path"]).resolve() == expected_db
    assert Path(payload["resumes_dir"]).resolve() == expected_resumes
    assert expected_db.is_file()
    assert expected_resumes.is_dir()
    assert not (other_cwd / ".offerbomber").exists()


def test_ui_uses_config_defaults_and_falls_back_when_port_busy(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["init", "--json"]).exit_code == 0

    import yaml

    # Pick a guaranteed-free port, write it into config.yaml, and verify `ui` uses it.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        free_port = int(probe.getsockname()[1])

    cfg_path = tmp_path / "config.yaml"
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    raw["app"]["ui_host"] = "127.0.0.1"
    raw["app"]["ui_port"] = free_port
    cfg_path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")

    captured: dict[str, object] = {}
    fake_web_mod = types.ModuleType("offerbomber.web.server")
    fake_web_pkg = types.ModuleType("offerbomber.web")
    fake_web_mod.create_web_app = lambda ctx: "FAKE_ASGI_APP"
    monkeypatch.setitem(sys.modules, "offerbomber.web", fake_web_pkg)
    monkeypatch.setitem(sys.modules, "offerbomber.web.server", fake_web_mod)
    monkeypatch.setattr(
        "uvicorn.run",
        lambda web_app, host, port: captured.update({"app": web_app, "host": host, "port": port}),
    )

    res_free = runner.invoke(app, ["ui", "--no-browser"])
    assert res_free.exit_code == 0, res_free.stdout
    assert captured["host"] == "127.0.0.1"
    assert captured["port"] == free_port

    # Now occupy free_port and verify `ui` falls back to an available ephemeral port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
        blocker.bind(("127.0.0.1", free_port))
        blocker.listen(1)

        captured.clear()
        res_busy = runner.invoke(app, ["ui", "--no-browser"])
        assert res_busy.exit_code == 0, res_busy.stdout
        assert captured["host"] == "127.0.0.1"
        assert isinstance(captured["port"], int)
        assert captured["port"] != free_port
        assert captured["port"] > 0

        # Explicit --port overrides config without auto-fallback
        captured.clear()
        res_explicit = runner.invoke(app, ["ui", "--port", "9123", "--no-browser"])
        assert res_explicit.exit_code == 0
        assert captured["port"] == 9123


def test_ui_background_status_and_stop_lifecycle(tmp_path: Path, monkeypatch):
    import urllib.request

    repo_root = Path(__file__).resolve().parents[1]
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYTHONPATH", str(repo_root / "src"))
    assert runner.invoke(app, ["init", "--json"]).exit_code == 0

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        free_port = int(probe.getsockname()[1])

    # Mutual exclusion check
    bad = runner.invoke(app, ["ui", "--background", "--stop", "--json"])
    assert bad.exit_code != 0
    assert _parse_json_stdout(bad)["error"] == "invalid_input"

    # Initially not running
    s0 = runner.invoke(app, ["ui", "--status", "--json"])
    assert s0.exit_code == 0
    assert _parse_json_stdout(s0)["running"] is False

    try:
        start = runner.invoke(
            app,
            ["ui", "--background", "--port", str(free_port), "--no-browser", "--json"],
        )
        assert start.exit_code == 0, start.stdout + start.stderr
        sp = _parse_json_stdout(start)
        assert sp["ok"] is True
        assert sp["running"] is True
        assert sp["already_running"] is False
        assert sp["pid"] > 0
        assert sp["url"] == f"http://127.0.0.1:{free_port}"

        with urllib.request.urlopen(f"{sp['url']}/api/health", timeout=3) as resp:
            assert resp.status == 200
            assert json.loads(resp.read().decode("utf-8")) == {"ok": True, "version": "1.0.0"}

        # Idempotent re-start reports already_running=True with same PID
        start2 = runner.invoke(
            app,
            ["ui", "--background", "--port", str(free_port), "--no-browser", "--json"],
        )
        assert start2.exit_code == 0
        sp2 = _parse_json_stdout(start2)
        assert sp2["ok"] is True
        assert sp2["already_running"] is True
        assert sp2["pid"] == sp["pid"]

        # Status reports running=True
        s1 = runner.invoke(app, ["ui", "--status", "--json"])
        assert s1.exit_code == 0
        s1p = _parse_json_stdout(s1)
        assert s1p["running"] is True
        assert s1p["pid"] == sp["pid"]
    finally:
        stop_res = runner.invoke(app, ["ui", "--stop", "--json"])
        assert stop_res.exit_code == 0, stop_res.stdout + stop_res.stderr
        stop_payload = _parse_json_stdout(stop_res)
        assert stop_payload["ok"] is True

    # Confirm cleanly stopped
    s2 = runner.invoke(app, ["ui", "--status", "--json"])
    assert s2.exit_code == 0
    assert _parse_json_stdout(s2)["running"] is False
