"""Host-agnostic MCP tool implementations for OfferBomber v1.0.

All intelligent reasoning (JD understanding, job matching/scoring, email drafting)
lives in the AI host (WorkBuddy, DeepSeek Harness, Codex, Claude Code).
OfferBomber exposes strictly 10 deterministic tools over the local SQLite database
and IMAP sync engine, with ZERO built-in LLM keys and ZERO email-sending tools.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ...app import AppContext
from ...applications.email_service import EmailService
from ...applications.pipeline import ApplicationPipeline
from ...core.jobs_service import JobsService
from ...profile.service import ProfileService

TOOL_NAMES: tuple[str, ...] = (
    "get_profile_and_resumes",
    "import_jobs",
    "list_jobs",
    "update_job_matches",
    "update_job_stage",
    "create_application_drafts",
    "list_applications",
    "sync_inbox",
    "resolve_email_review",
    "get_dashboard_summary",
)


def _ok(payload: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, **payload}


def _fail(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "error": code, "message": message, **extra}


class McpToolkit:
    """Deterministic v1 capabilities exposed via MCP and tested directly."""

    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self._profile = ProfileService(
            ctx.sessions, resumes_dir=ctx.settings.storage.resumes_dir
        )
        self._jobs = JobsService(ctx.sessions)
        self._email = EmailService(ctx.sessions, ctx.settings)
        self._pipeline = ApplicationPipeline(
            ctx.sessions, ctx.settings, email_service=self._email
        )

    # 1. get_profile_and_resumes
    def get_profile_and_resumes(
        self, include_resume_text: bool = True
    ) -> dict[str, Any]:
        """Read personal quick-copy profile card and all stored PDF resumes."""
        profile = self._profile.get_profile()
        raw_resumes = self._profile.list_resumes()
        resumes: list[dict[str, Any]] = []
        for item in raw_resumes:
            entry: dict[str, Any] = {
                "id": item["id"],
                "label": item["label"],
                "file_name": item["file_name"],
                "file_path": item["file_path"],
                "tags": item["tags"],
                "is_default": item["is_default"],
                "extractable": item["extractable"],
                "created_at": item["created_at"],
            }
            if include_resume_text:
                entry["extracted_text"] = item["extracted_text"]
            resumes.append(entry)
        return _ok({"profile": profile, "resumes": resumes})

    # 2. import_jobs
    def import_jobs(
        self,
        jobs: list[dict[str, Any]] | None = None,
        file_path: str = "",
        raw_text: str = "",
        source_type: str = "host_search",
    ) -> dict[str, Any]:
        """Import structured jobs, a local CSV/JSON file, or raw JD text with Chinese-safe dedup."""
        effective_source = source_type or "host_search"
        if jobs is not None:
            if not isinstance(jobs, list):
                return _fail("invalid_input", "'jobs' must be a list of job objects")
            return self._jobs.import_jobs(
                jobs, fmt="json", source_type=effective_source
            )
        if file_path and file_path.strip():
            target = Path(file_path.strip())
            if not target.is_file():
                return _fail(
                    "file_not_found",
                    f"job source file not found: {target}",
                    total=0,
                    created=0,
                    merged=0,
                    skipped=0,
                    errors=[f"file not found: {target}"],
                    job_ids=[],
                )
            return self._jobs.import_jobs(
                target, fmt="auto", source_type=effective_source
            )
        if raw_text and raw_text.strip():
            return self._jobs.import_jobs(
                raw_text, fmt="auto", source_type=effective_source
            )
        return _fail(
            "missing_input",
            "provide 'jobs', 'file_path', or 'raw_text'",
            total=0,
            created=0,
            merged=0,
            skipped=0,
            errors=["missing input"],
            job_ids=[],
        )

    # 3. list_jobs
    def list_jobs(
        self,
        stage: str = "",
        channel: str = "",
        location: str = "",
        min_score: float | None = None,
        query: str = "",
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Query local jobs with optional stage/channel/location/score/keyword filters."""
        return self._jobs.list_jobs(
            stage=stage or None,
            channel=channel or None,
            location=location or None,
            min_score=min_score,
            query=query or None,
            limit=limit,
            offset=offset,
        )

    # 4. update_job_matches
    def update_job_matches(self, matches: list[dict[str, Any]]) -> dict[str, Any]:
        """Write host-computed match_score (0..100), match_reason, and recommended_resume_id."""
        if not isinstance(matches, list):
            return _fail("invalid_input", "'matches' must be a list of match objects")
        return self._jobs.update_job_matches(matches)

    # 5. update_job_stage
    def update_job_stage(
        self,
        job_ids: list[int],
        stage: str,
        note: str = "",
    ) -> dict[str, Any]:
        """Batch-transition job stages and record status_events timeline entries."""
        if not isinstance(job_ids, list):
            return _fail("invalid_input", "'job_ids' must be a list of integers")
        return self._jobs.update_job_stage(
            job_ids, stage, trigger="user", note=note
        )

    # 6. create_application_drafts
    def create_application_drafts(
        self, drafts: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Create/update email application DRAFTs (never sends email; requires recipient_evidence)."""
        if not isinstance(drafts, list):
            return _fail("invalid_input", "'drafts' must be a list of draft objects")
        return self._pipeline.create_drafts(drafts)

    # 7. list_applications
    def list_applications(
        self,
        status: str = "",
        channel: str = "",
        job_id: int | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """List email drafts/sends and manual portal applications."""
        apps = self._pipeline.list_applications(
            status=status, channel=channel, job_id=job_id, limit=limit
        )
        return _ok({"count": len(apps), "applications": apps})

    # 8. sync_inbox
    def sync_inbox(
        self,
        account_id: int | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Incrementally sync IMAP inbox replies, auto-link high-confidence matches, queue ambiguous ones."""
        result = self._email.sync_inbox(account_id=account_id, limit=limit)
        if not result.get("ok") and "message" not in result:
            result["message"] = result.get("error", "inbox sync failed")
        return result

    # 9. resolve_email_review
    def resolve_email_review(
        self,
        email_message_id: int,
        action: str,
        job_id: int | None = None,
        new_stage: str = "",
    ) -> dict[str, Any]:
        """Confirm or ignore a pending email in the manual review queue."""
        return self._email.resolve_email_review(
            email_message_id,
            action,
            job_id=job_id,
            new_stage=new_stage or None,
        )

    # 10. get_dashboard_summary
    def get_dashboard_summary(self) -> dict[str, Any]:
        """Return stage counts, channel counts, daily send quota, and pending queues."""
        return self._pipeline.get_dashboard_summary()
