"""Unit and integration tests for ProfileService, Resume library, and JobsService."""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf
import pytest

from offerbomber.core.dedup import compute_dedup_key
from offerbomber.core.jobs_service import STAGES, JobsService, infer_channel
from offerbomber.profile.service import ProfileService


def _make_pdf(path: Path, text: str) -> Path:
    doc = pymupdf.open()
    page = doc.new_page()
    for idx, line in enumerate(text.splitlines()):
        page.insert_text((72, 72 + idx * 14), line, fontsize=10)
    doc.save(str(path))
    doc.close()
    return path


def test_profile_card_singleton_and_json_fields(session_factory):
    svc = ProfileService(session_factory)
    initial = svc.get_profile()
    assert initial["id"] == 1
    assert initial["target_roles"] == []
    assert initial["target_cities"] == []
    assert initial["links"] == {}

    updated = svc.update_profile(
        {
            "name": "张三",
            "phone": "13800138000",
            "email": "zhangsan@example.com",
            "school": "清华大学",
            "major": "计算机科学",
            "degree": "硕士",
            "graduation_year": "2026",
            "target_roles": ["后端工程师", "AI应用研发"],
            "target_cities": "北京, 上海",
            "self_intro": "熟悉 Python/Go 分布式系统开发。",
            "links": {"github": "https://github.com/zhangsan", "blog": "https://example.com"},
        }
    )
    assert updated["name"] == "张三"
    assert updated["target_roles"] == ["后端工程师", "AI应用研发"]
    assert updated["target_cities"] == ["北京", "上海"]
    assert updated["links"]["github"] == "https://github.com/zhangsan"

    # Partial update preserves untouched fields
    partial = svc.update_profile({"phone": "13900139000"})
    assert partial["phone"] == "13900139000"
    assert partial["name"] == "张三"
    assert partial["target_roles"] == ["后端工程师", "AI应用研发"]


def test_resume_upload_sha256_collision_and_scanned_pdf(session_factory, tmp_path: Path):
    resumes_dir = tmp_path / "resumes"
    svc = ProfileService(session_factory, resumes_dir=resumes_dir)

    pdf1 = _make_pdf(
        tmp_path / "src1" / "resume.pdf" if False else tmp_path / "resume_a.pdf",
        "Backend Engineer Resume\nPython Go SQL Distributed Systems Experience 2026",
    )
    pdf2 = _make_pdf(
        tmp_path / "resume_b.pdf",
        "ML Engineer Resume\nPyTorch Transformer Training and Evaluation Pipeline 2026",
    )
    scanned_pdf = _make_pdf(tmp_path / "scanned.pdf", "")

    # Path traversal in file_name is sanitized; distinct PDFs with identical filename don't collide
    r1 = svc.add_resume(
        pdf1.read_bytes(),
        file_name="../../evil/resume.pdf",
        label="后端版",
        tags=["后端", "Python"],
    )
    assert r1["duplicate"] is False
    assert r1["extractable"] is True
    assert r1["resume"]["file_name"] == "resume.pdf"
    assert r1["resume"]["is_default"] is True
    assert Path(r1["resume"]["file_path"]).name.startswith(r1["resume"]["file_sha256"][:12])

    r2 = svc.add_resume(
        pdf2.read_bytes(),
        file_name=r"C:\Users\me\Desktop\resume.pdf",
        label="算法版",
        tags="AI,PyTorch",
    )
    assert r2["duplicate"] is False
    assert r2["resume"]["file_name"] == "resume.pdf"
    assert r2["resume"]["file_path"] != r1["resume"]["file_path"]
    assert Path(r1["resume"]["file_path"]).is_file()
    assert Path(r2["resume"]["file_path"]).is_file()
    assert r2["resume"]["is_default"] is False

    # Duplicate SHA-256 returns duplicate=True without inserting a second row
    dup = svc.add_resume(pdf1.read_bytes(), file_name="copy.pdf", label="重复")
    assert dup["duplicate"] is True
    assert dup["resume"]["id"] == r1["resume"]["id"]

    # Scanned PDF is stored with extractable=False warning flag
    r3 = svc.add_resume(scanned_pdf, file_name="scanned.pdf", label="扫描件")
    assert r3["duplicate"] is False
    assert r3["extractable"] is False
    assert r3["resume"]["extractable"] is False

    # Non-PDF rejected cleanly
    bad = tmp_path / "not_pdf.pdf"
    bad.write_text("plain text", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid PDF"):
        svc.add_resume(bad, file_name="not_pdf.pdf")

    # Deleting default resume auto-promotes newest remaining resume
    assert len(svc.list_resumes()) == 3
    svc.set_default_resume(r1["resume"]["id"])
    assert svc.delete_resume(r1["resume"]["id"]) is True
    assert not Path(r1["resume"]["file_path"]).exists()
    remaining = svc.list_resumes()
    assert len(remaining) == 2
    assert any(item["is_default"] for item in remaining)
    default_item = next(item for item in remaining if item["is_default"])
    assert default_item["id"] == r3["resume"]["id"]


def test_infer_channel_variants():
    assert infer_channel("hr@acme.com", "https://acme.com/jobs/1", None) == "both"
    assert infer_channel("hr@acme.com", None, None) == "email"
    assert infer_channel(None, "https://acme.com/jobs/1", None) == "portal"
    assert infer_channel("hr@acme.com", "https://acme.com/jobs/1", "email") == "email"
    assert infer_channel("hr@acme.com", "https://acme.com/jobs/1", "portal") == "portal"
    assert infer_channel("", "", "email") == "portal"


def test_import_jobs_csv_json_text_dedup_merge_and_error_isolation(session_factory, tmp_path: Path):
    svc = JobsService(session_factory)

    # 1. UTF-8-SIG CSV with Chinese headers + one malformed row
    csv_path = tmp_path / "jobs.csv"
    csv_content = (
        "公司,岗位,城市,投递邮箱,网申链接,邮件主题格式,岗位描述\n"
        "字节跳动,后端研发实习生,北京,,https://jobs.bytedance.com/1,姓名-岗位,Go 微服务开发\n"
        "字节跳动,,上海,hr@bytedance.com,,,缺少岗位名称\n"
        "腾讯科技,AI 工程师,深圳,ai-hr@tencent.com,,,大模型推理优化\n"
    )
    csv_path.write_bytes(b"\xef\xbb\xbf" + csv_content.encode("utf-8"))

    res_csv = svc.import_jobs(csv_path, source_type="csv")
    assert res_csv["ok"] is True
    assert res_csv["created"] == 2
    assert res_csv["skipped"] == 1
    assert len(res_csv["errors"]) == 1

    # Verify initial StatusEvent logged
    first_id = res_csv["job_ids"][0]
    events = svc.get_job_events(first_id)
    assert len(events) == 1
    assert events[0]["from_stage"] is None
    assert events[0]["to_stage"] == "NEW"
    assert events[0]["trigger"] == "system"

    # Transition first job to SHORTLISTED
    svc.update_job_stage([first_id], "SHORTLISTED", note="选入待投")

    # 2. JSON enrichment merge: duplicate job gets apply_email + channel upgraded to 'both'
    # without resetting stage back to NEW!
    json_payload = json.dumps(
        [
            {
                "company": "字节 跳动",
                "title": "后端研发实习生",
                "location": "北京",
                "apply_email": "campus-backend@bytedance.com",
                "apply_url": "https://jobs.bytedance.com/1?utm_source=nowcoder",
                "description": "Go 微服务开发与高并发架构设计，提供转正机会。",
            }
        ],
        ensure_ascii=False,
    )
    res_json = svc.import_jobs(json_payload, fmt="json", source_type="host_search")
    assert res_json["created"] == 0
    assert res_json["merged"] == 1
    merged_job = svc.get_job(first_id)
    assert merged_job is not None
    assert merged_job["apply_email"] == "campus-backend@bytedance.com"
    assert merged_job["channel"] == "both"
    assert merged_job["stage"] == "SHORTLISTED"
    assert "高并发" in merged_job["description"]

    # 3. Aggregated shared source_url preserves multiple distinct roles
    shared_url = "https://www.nowcoder.com/discuss/998877?utm_source=app"
    res_multi = svc.import_jobs(
        [
            {
                "company": "美团",
                "title": "Java 研发",
                "location": "北京",
                "source_url": shared_url,
                "description": "交易核心链路",
            },
            {
                "company": "美团",
                "title": "前端研发",
                "location": "上海",
                "source_url": shared_url,
                "description": "React 平台研发",
            },
        ],
        source_type="host_search",
    )
    assert res_multi["created"] == 2
    assert len(set(res_multi["job_ids"])) == 2

    # 4. Unstructured plain text import
    raw_text = (
        "公司: 小红书\n"
        "岗位: 数据分析实习生\n"
        "城市: 上海\n"
        "邮箱: data-hr@xiaohongshu.com\n"
        "主题: 姓名-学校-数据分析\n"
        "负责社区内容指标体系建设。\n"
        "\n"
        "米哈游 - 客户端实习生\n"
        "https://jobs.mihoyo.com/role/42\n"
    )
    res_text = svc.import_jobs(raw_text, fmt="text", source_type="text")
    assert res_text["created"] == 2

    # Filtering & querying
    listed = svc.list_jobs(query="小红书")
    assert listed["total"] == 1
    assert listed["jobs"][0]["apply_email"] == "data-hr@xiaohongshu.com"
    assert listed["jobs"][0]["channel"] == "email"


def test_compute_dedup_key_collision_resistance():
    k1 = compute_dedup_key("字节跳动", "后端实习", "北京", description="描述A")
    k2 = compute_dedup_key("字节跳动", "前端实习", "北京", description="描述A")
    k3 = compute_dedup_key("字节跳动", "后端实习", "上海", description="描述A")
    k4 = compute_dedup_key("字节跳动", "后端实习", "北京", description="描述B")
    assert len({k1, k2, k3, k4}) == 4


def test_update_job_matches_and_stages(session_factory, tmp_path: Path):
    profile_svc = ProfileService(session_factory, resumes_dir=tmp_path / "resumes")
    pdf = _make_pdf(tmp_path / "cv.pdf", "Backend Python Go Engineer Resume Content")
    resume_id = profile_svc.add_resume(pdf, file_name="cv.pdf", label="后端主简历")["resume"]["id"]

    jobs_svc = JobsService(session_factory)
    created = jobs_svc.import_jobs(
        [
            {
                "company": "阿里云",
                "title": "云计算研发",
                "location": "杭州",
                "apply_email": "cloud@alibaba-inc.com",
            }
        ]
    )
    job_id = created["job_ids"][0]

    score_res = jobs_svc.update_job_matches(
        [
            {
                "job_id": job_id,
                "match_score": 92.5,
                "match_reason": "Python/分布式技能高度匹配",
                "recommended_resume_id": resume_id,
            },
            {"job_id": job_id, "match_score": 150.0, "match_reason": "out of bounds"},
        ]
    )
    assert score_res["updated"] == 1
    assert len(score_res["errors"]) == 1

    job = jobs_svc.get_job(job_id)
    assert job is not None
    assert job["match_score"] == 92.5
    assert job["recommended_resume_id"] == resume_id
    assert job["recommended_resume_label"] == "后端主简历"

    # Stage transitions & invalid stage rejection
    bad_stage = jobs_svc.update_job_stage([job_id], "UNKNOWN_STAGE")
    assert bad_stage["ok"] is False

    for target in STAGES[1:]:
        res = jobs_svc.update_job_stage([job_id], target, note=f"move to {target}")
        assert res["ok"] is True and res["updated"] == 1

    events = jobs_svc.get_job_events(job_id)
    assert [ev["to_stage"] for ev in events] == list(STAGES)
