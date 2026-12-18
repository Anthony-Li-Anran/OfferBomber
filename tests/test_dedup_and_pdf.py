"""Migrated and expanded unit tests for Chinese-safe job dedup and PDF extraction."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

from offerbomber.core.dedup import (
    JobCandidate,
    JobDeduplicator,
    compute_dedup_key,
    normalize_key,
    normalize_url,
    normalize_whitespace,
    strip_html,
)
from offerbomber.profile.pdf import PyMuPDFExtractor
from offerbomber.storage.models import Job

SAMPLE_RESUME = """Jane Doe
jane.doe@example.com
+86 13800138000
SUMMARY
Machine learning researcher focused on pretraining.
EDUCATION
Peking University Master Computer Science 2020 - 2023
RESEARCH
Research on large model pretraining
- Built a distributed training pipeline with PyTorch
- Evaluated data mixtures on downstream benchmarks
SKILLS
Python, PyTorch, SQL, Linux
"""


def _make_pdf(path: Path, text: str = SAMPLE_RESUME) -> Path:
    document = pymupdf.open()
    page = document.new_page()
    for index, line in enumerate(text.splitlines()):
        page.insert_text((72, 72 + index * 16), line, fontsize=10)
    document.save(str(path))
    document.close()
    return path


def _insert_v1_job(
    session,
    *,
    company: str,
    title: str,
    location: str = "北京",
    apply_url: str = "",
    source_url: str = "",
    external_id: str = "",
    source_type: str = "manual",
    description: str = "研究大模型预训练",
) -> Job:
    job = Job(
        title=title,
        company=company,
        location=location,
        apply_url=apply_url or None,
        source_url=source_url or None,
        external_id=external_id or None,
        source_type=source_type,
        description=description,
        dedup_key=compute_dedup_key(
            company=company,
            title=title,
            location=location,
            apply_url=apply_url,
            external_id=external_id,
            source_type=source_type,
            description=description,
        ),
    )
    session.add(job)
    session.flush()
    return job


def test_normalize_key_preserves_chinese_and_unicode_case():
    assert normalize_key("字节跳动") == "字节跳动"
    assert normalize_key("字 节 跳 动") == "字节跳动"
    assert normalize_key("字节跳动（北京）") == "字节跳动北京"
    assert normalize_key("UBER\u202fTechnologies") == "uber technologies"
    assert normalize_key(" Straße  ") == "strasse"
    assert normalize_key("字节跳动") != normalize_key("字节互联")


def test_url_and_html_normalization():
    assert (
        normalize_url("HTTPS://Jobs.Example.COM/roles/123/?utm_source=x&ref=abc&id=9#top")
        == "https://jobs.example.com/roles/123?id=9"
    )
    assert strip_html("<p>Hello <b>World</b></p><script>bad()</script>") == "Hello World"
    assert normalize_whitespace("  a \n\t b  ") == "a b"


def test_chinese_jobs_from_different_companies_are_not_collapsed(session_factory):
    with session_factory() as s:
        _insert_v1_job(s, company="字节跳动", title="机器学习实习生", external_id="1", source_type="csv")
        _insert_v1_job(s, company="腾讯科技", title="机器学习实习生", external_id="2", source_type="csv")
        s.commit()

        dedup = JobDeduplicator(s)
        assert (
            dedup.find(
                JobCandidate(
                    title="机器学习工程师",
                    company="字节跳动",
                    location="北京",
                    external_id="3",
                    source_type="csv",
                    description="研究大模型预训练",
                )
            ).job
            is None
        )
        assert (
            dedup.find(
                JobCandidate(
                    title="机器学习实习生",
                    company="字节跳动",
                    location="北京",
                    external_id="4",
                    source_type="csv",
                    description="研究大模型预训练",
                )
            ).job
            is not None
        )


def test_aggregated_source_url_does_not_collapse_distinct_roles(session_factory):
    shared_post = "https://www.nowcoder.com/discuss/123456?utm_source=share"
    with session_factory() as s:
        j1 = _insert_v1_job(
            s,
            company="字节跳动",
            title="后端研发实习生",
            source_url=shared_post,
            description="Go/Python 微服务开发",
        )
        j2 = _insert_v1_job(
            s,
            company="字节跳动",
            title="前端研发实习生",
            source_url=shared_post,
            description="React/TypeScript 页面开发",
        )
        assert j1.dedup_key != j2.dedup_key
        s.commit()

        dedup = JobDeduplicator(s)
        # Same source_url + different title must NOT match
        assert (
            dedup.find(
                JobCandidate(
                    company="字节跳动",
                    title="算法实习生",
                    location="上海",
                    source_url=shared_post,
                    description="NLP 预训练",
                )
            ).job
            is None
        )
        # Same source_url + same company/title DOES match when apply_url is absent
        matched = dedup.find(
            JobCandidate(
                company="字节 跳动",
                title="后端研发实习生",
                location="",
                source_url="https://www.nowcoder.com/discuss/123456",
                description="完全不同的描述摘要",
            )
        )
        assert matched.job is not None and matched.job.id == j1.id


def test_apply_url_standalone_match_and_dedup_key_uniqueness(session_factory):
    with session_factory() as s:
        j1 = _insert_v1_job(
            s,
            company="美团",
            title="Java 后端",
            apply_url="https://zhaopin.meituan.com/job/99?utm_medium=social",
        )
        s.commit()
        dedup = JobDeduplicator(s)
        matched = dedup.find(
            JobCandidate(
                company="美团点评",
                title="Java 研发",
                apply_url="https://zhaopin.meituan.com/job/99/",
            )
        )
        assert matched.job is not None and matched.job.id == j1.id


def test_pdf_text_extraction_and_scanned_detection(tmp_path: Path):
    extractor = PyMuPDFExtractor()
    doc = extractor.extract(_make_pdf(tmp_path / "resume.pdf"))
    assert doc.extractable is True
    assert doc.page_count == 1
    assert "Machine learning researcher" in doc.text
    assert len(doc.file_sha256) == 64

    scanned = extractor.extract(_make_pdf(tmp_path / "blank.pdf", text=""))
    assert scanned.extractable is False
    assert scanned.page_count == 1

    with pytest.raises(FileNotFoundError):
        extractor.extract(tmp_path / "missing.pdf")


def test_sample_resume_fixture_extractable():
    sample = Path(__file__).resolve().parents[1] / "examples" / "sample_resume.pdf"
    if sample.is_file():
        doc = PyMuPDFExtractor().extract(sample)
        assert doc.page_count >= 1
        assert len(doc.file_sha256) == 64
