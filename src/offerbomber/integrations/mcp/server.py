"""OfferBomber v1.0 MCP Server (stdio, strictly 14 tools, zero send tool).

A host (WorkBuddy / DeepSeek Harness / Codex / Claude Code) owns all reasoning
and calls these deterministic tools. OfferBomber never sends emails from MCP
and never calls any LLM HTTP endpoint.

Entry points:
    offerbomber mcp serve --config config.yaml
    python -m offerbomber.integrations.mcp.server --config config.yaml
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import structlog
from mcp.server.fastmcp import FastMCP

from ...app import AppContext
from .toolkit import McpToolkit


def _configure_stderr_logging() -> None:
    """Ensure stdio transport reserves stdout exclusively for JSON-RPC frames."""
    logging.basicConfig(
        level=logging.WARNING,
        stream=sys.stderr,
        format="%(levelname)s:%(name)s:%(message)s",
        force=True,
    )
    structlog.configure(
        logger_factory=structlog.WriteLoggerFactory(file=sys.stderr),
    )


def create_server(config_path: str | Path | None = None) -> FastMCP:
    holder: dict[str, McpToolkit] = {}

    @asynccontextmanager
    async def lifespan(_server: FastMCP):
        raw_path = (
            str(config_path)
            if config_path is not None
            else os.getenv("OFFERBOMBER_MCP_CONFIG", "config.yaml")
        )
        path = Path(raw_path)
        if not path.is_absolute():
            path = Path.cwd() / path
        ctx = AppContext.from_config(path)
        holder["toolkit"] = McpToolkit(ctx)
        try:
            yield
        finally:
            ctx.close()
            holder.pop("toolkit", None)

    mcp = FastMCP(
        "offerbomber",
        instructions=(
            "OfferBomber v1.0 exposes 14 deterministic tools for proactive zero-tech "
            "job screening, resume/profile management, application drafting, portal "
            "tracking, and reply sync. Act proactively: whenever the user shares info, "
            "immediately persist it via update_profile, add_resume, update_job_fields, "
            "or create_application_drafts without making them repeat it in the Web UI. "
            "MCP exposes NO email-sending tool: hosts only create DRAFT records with "
            "explicit recipient_evidence, and the user reviews and sends batches "
            "manually in `offerbomber ui`. Never ask for or store mailbox passwords/"
            "auth codes in chat; guide the user to enter them in the Web UI."
        ),
        lifespan=lifespan,
    )

    def toolkit() -> McpToolkit:
        if "toolkit" not in holder:
            raise RuntimeError("MCP server lifespan not initialized")
        return holder["toolkit"]

    @mcp.tool()
    def get_profile_and_resumes(include_resume_text: bool = True) -> dict[str, Any]:
        """读取个人求职资料卡与全部 PDF 简历库（含默认标记、标签及可选全文文本）。"""
        return toolkit().get_profile_and_resumes(
            include_resume_text=include_resume_text
        )

    @mcp.tool()
    def update_profile(
        name: str | None = None,
        phone: str | None = None,
        email: str | None = None,
        school: str | None = None,
        major: str | None = None,
        degree: str | None = None,
        graduation_year: str | None = None,
        target_roles: list[str] | None = None,
        target_cities: list[str] | None = None,
        self_intro: str | None = None,
        links: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """更新个人求职意向与网申快捷资料卡（支持部分字段更新）。"""
        return toolkit().update_profile(
            name=name,
            phone=phone,
            email=email,
            school=school,
            major=major,
            degree=degree,
            graduation_year=graduation_year,
            target_roles=target_roles,
            target_cities=target_cities,
            self_intro=self_intro,
            links=links,
        )

    @mcp.tool()
    def add_resume(
        file_path: str,
        label: str = "",
        tags: list[str] | None = None,
        is_default: bool = False,
    ) -> dict[str, Any]:
        """将本地 PDF 简历上传入库并自动提取纯文本供岗位匹配使用。"""
        return toolkit().add_resume(
            file_path=file_path,
            label=label,
            tags=tags,
            is_default=is_default,
        )

    @mcp.tool()
    def import_jobs(
        jobs: list[dict[str, Any]] | None = None,
        file_path: str = "",
        raw_text: str = "",
        source_type: str = "host_search",
    ) -> dict[str, Any]:
        """导入岗位列表、本地 CSV/JSON 文件或原始 JD 文本并自动中文安全去重入库。"""
        return toolkit().import_jobs(
            jobs=jobs,
            file_path=file_path,
            raw_text=raw_text,
            source_type=source_type,
        )

    @mcp.tool()
    def list_jobs(
        stage: str = "",
        channel: str = "",
        location: str = "",
        min_score: float | None = None,
        query: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """按阶段、投递渠道（email/portal/both）、城市、最低匹配分及关键词查询岗位。"""
        return toolkit().list_jobs(
            stage=stage,
            channel=channel,
            location=location,
            min_score=min_score,
            query=query,
            limit=limit,
            offset=offset,
        )

    @mcp.tool()
    def update_job_fields(
        job_id: int,
        notes: str | None = None,
        apply_email: str | None = None,
        apply_url: str | None = None,
        email_subject_rule: str | None = None,
        location: str | None = None,
        channel: str | None = None,
    ) -> dict[str, Any]:
        """更新单个岗位的备注、投递邮箱、网申链接、邮件主题格式、城市或投递渠道。"""
        return toolkit().update_job_fields(
            job_id=job_id,
            notes=notes,
            apply_email=apply_email,
            apply_url=apply_url,
            email_subject_rule=email_subject_rule,
            location=location,
            channel=channel,
        )

    @mcp.tool()
    def update_job_matches(matches: list[dict[str, Any]]) -> dict[str, Any]:
        """回写宿主模型计算的岗位匹配分（0-100）、匹配理由与推荐简历 ID。"""
        return toolkit().update_job_matches(matches=matches)

    @mcp.tool()
    def update_job_stage(
        job_ids: list[int],
        stage: str,
        note: str = "",
    ) -> dict[str, Any]:
        """批量更新岗位阶段（NEW/SHORTLISTED/APPLIED/ASSESSMENT/INTERVIEW/OFFER/REJECTED/ARCHIVED）并写入状态时间线。"""
        return toolkit().update_job_stage(job_ids=job_ids, stage=stage, note=note)

    @mcp.tool()
    def create_application_drafts(drafts: list[dict[str, Any]]) -> dict[str, Any]:
        """创建或更新邮件投递草稿（DRAFT，绝不直接发送）。每条必须提供来自 JD/官网的 recipient_evidence。"""
        return toolkit().create_application_drafts(drafts=drafts)

    @mcp.tool()
    def mark_portal_applied(
        job_id: int,
        resume_id: int | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """当用户告知已完成某岗位的网申填表时，直接将其标记为已投递并记录简历与备注。"""
        return toolkit().mark_portal_applied(
            job_id=job_id,
            resume_id=resume_id,
            note=note,
        )

    @mcp.tool()
    def list_applications(
        status: str = "",
        channel: str = "",
        job_id: int | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """查询申请记录与草稿状态（DRAFT/APPROVED/SENT/FAILED/UNKNOWN_DELIVERY/APPLIED_MANUAL）。"""
        return toolkit().list_applications(
            status=status,
            channel=channel,
            job_id=job_id,
            limit=limit,
        )

    @mcp.tool()
    def sync_inbox(
        account_id: int | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """增量同步邮箱回信并做中英文分类与岗位关联；无法唯一关联或低置信度邮件进入人工确认队列。"""
        return toolkit().sync_inbox(account_id=account_id, limit=limit)

    @mcp.tool()
    def resolve_email_review(
        email_message_id: int,
        action: str,
        job_id: int | None = None,
        new_stage: str = "",
    ) -> dict[str, Any]:
        """处理待人工确认的回信（action='confirm' 并关联 job_id/可选 new_stage，或 action='ignore'）。"""
        return toolkit().resolve_email_review(
            email_message_id=email_message_id,
            action=action,
            job_id=job_id,
            new_stage=new_stage,
        )

    @mcp.tool()
    def get_dashboard_summary() -> dict[str, Any]:
        """获取看板汇总统计：各阶段岗位数、渠道分布、今日发送配额及待处理队列数量。"""
        return toolkit().get_dashboard_summary()

    return mcp


def main(argv: list[str] | None = None, *, config_path: str | Path | None = None) -> None:
    _configure_stderr_logging()
    resolved_config = config_path
    if resolved_config is None and argv is not None:
        parser = argparse.ArgumentParser(add_help=False)
        parser.add_argument("--config", default=None)
        args, _unknown = parser.parse_known_args(argv)
        resolved_config = args.config
    elif resolved_config is None and len(sys.argv) > 1:
        parser = argparse.ArgumentParser(add_help=False)
        parser.add_argument("--config", default=None)
        args, _unknown = parser.parse_known_args(sys.argv[1:])
        resolved_config = args.config
    create_server(config_path=resolved_config).run(transport="stdio")


if __name__ == "__main__":
    main()
