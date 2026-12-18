"""FastAPI REST backend and static dashboard server for OfferBomber v1.0.

All database, PyMuPDF, file, SMTP, and IMAP route handlers are intentionally
defined as synchronous ``def`` functions so FastAPI runs blocking I/O in
AnyIO's worker threadpool without stalling the ASGI event loop.
"""

from __future__ import annotations

import importlib.resources
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from offerbomber.app import AppContext
from offerbomber.applications.email_presets import PRESETS, preset_for_address
from offerbomber.applications.email_provider import validate_pdf
from offerbomber.applications.email_service import EmailService
from offerbomber.applications.pipeline import UNSET, ApplicationPipeline
from offerbomber.config import VERSION
from offerbomber.core.jobs_service import JobsService
from offerbomber.profile.service import ProfileService


def _resolve_static_dir() -> Path:
    local = Path(__file__).resolve().parent / "static"
    if local.is_dir():
        return local
    packaged = Path(str(importlib.resources.files("offerbomber.web") / "static"))
    return packaged


# ---------------- Pydantic Request Models ----------------


class ProfileUpdateRequest(BaseModel):
    name: str | None = None
    phone: str | None = None
    email: str | None = None
    school: str | None = None
    major: str | None = None
    degree: str | None = None
    graduation_year: str | None = None
    target_roles: list[str] | str | None = None
    target_cities: list[str] | str | None = None
    self_intro: str | None = None
    links: dict[str, str] | str | None = None


class JobsImportRequest(BaseModel):
    jobs: list[dict[str, Any]] | None = None
    raw_text: str | None = None
    format: str = "auto"
    source_type: str = "manual"


class JobsStageRequest(BaseModel):
    job_ids: list[int] = Field(default_factory=list)
    stage: str
    note: str = ""


class JobPatchRequest(BaseModel):
    notes: str | None = None
    apply_email: str | None = None
    apply_url: str | None = None
    email_subject_rule: str | None = None
    location: str | None = None
    channel: str | None = None
    stage: str | None = None


class DraftItem(BaseModel):
    job_id: int
    recipient_email: str
    recipient_evidence: str
    subject: str
    body: str
    resume_id: int | None = None
    email_account_id: int | None = None


class DraftBatchRequest(BaseModel):
    drafts: list[DraftItem] | None = None
    job_id: int | None = None
    recipient_email: str | None = None
    recipient_evidence: str | None = None
    subject: str | None = None
    body: str | None = None
    resume_id: int | None = None
    email_account_id: int | None = None


class ApplicationPatchRequest(BaseModel):
    recipient_email: str | None = None
    recipient_evidence: str | None = None
    subject: str | None = None
    body: str | None = None
    resume_id: int | None = None
    email_account_id: int | None = None


class ApplicationIdsRequest(BaseModel):
    application_ids: list[int] = Field(default_factory=list)


class SendApplicationsRequest(BaseModel):
    application_ids: list[int] | None = None
    confirm: bool = False


class ResolveUncertainRequest(BaseModel):
    action: str


class MarkPortalRequest(BaseModel):
    job_id: int
    resume_id: int | None = None
    note: str = ""


class EmailAccountSetupRequest(BaseModel):
    address: str
    preset: str = ""
    incoming: dict[str, Any] | None = None
    outgoing: dict[str, Any] | None = None
    imap_host: str | None = None
    imap_port: int | None = None
    imap_security: str | None = None
    smtp_host: str | None = None
    smtp_port: int | None = None
    smtp_security: str | None = None
    auth_method: str | None = None
    credential_ref: str | None = None
    secret: str | None = None
    backend: str = "auto"
    is_default: bool = True


class EmailDoctorRequest(BaseModel):
    account_id: int | None = None


class EmailSyncRequest(BaseModel):
    account_id: int | None = None
    limit: int = Field(default=50, ge=1, le=500)


class ResolveEmailReviewRequest(BaseModel):
    action: str
    job_id: int | None = None
    new_stage: str | None = None


class SettingsUpdateRequest(BaseModel):
    daily_send_limit: int | None = None
    send_interval_seconds: float | None = None


# ---------------- Application Factory ----------------


def create_web_app(
    ctx: AppContext,
    *,
    email_service: EmailService | None = None,
    pipeline: ApplicationPipeline | None = None,
) -> FastAPI:
    """Create the FastAPI application bound to *ctx*."""
    app = FastAPI(title="OfferBomber", version=VERSION)

    resumes_dir = ctx.resumes_dir
    profile_svc = ProfileService(ctx.sessions, resumes_dir=resumes_dir)
    jobs_svc = JobsService(ctx.sessions)
    email_svc = email_service or EmailService(ctx.sessions, ctx.settings)
    app_pipeline = pipeline or ApplicationPipeline(
        ctx.sessions, ctx.settings, email_service=email_svc
    )

    app.state.ctx = ctx
    app.state.profile_service = profile_svc
    app.state.jobs_service = jobs_svc
    app.state.email_service = email_svc
    app.state.pipeline = app_pipeline

    static_dir = _resolve_static_dir()
    if static_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        index_file = static_dir / "index.html"
        if not index_file.is_file():
            raise HTTPException(status_code=404, detail="dashboard index.html not found")
        return HTMLResponse(content=index_file.read_text(encoding="utf-8"))

    # ---------------- Health & Summary ----------------

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "version": VERSION}

    @app.get("/api/summary")
    def summary() -> dict[str, Any]:
        return app_pipeline.get_dashboard_summary()

    # ---------------- Profile & Resumes ----------------

    @app.get("/api/profile")
    def get_profile() -> dict[str, Any]:
        return {"ok": True, "profile": profile_svc.get_profile()}

    @app.put("/api/profile")
    def update_profile(payload: ProfileUpdateRequest) -> dict[str, Any]:
        data = payload.model_dump(exclude_none=True)
        try:
            updated = profile_svc.update_profile(data)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "profile": updated}

    @app.get("/api/resumes")
    def list_resumes() -> dict[str, Any]:
        return {"ok": True, "resumes": profile_svc.list_resumes()}

    @app.post("/api/resumes")
    def upload_resume(
        file: Annotated[UploadFile, File()],
        label: Annotated[str, Form()] = "",
        tags: Annotated[str, Form()] = "",
        is_default: Annotated[bool, Form()] = False,
    ) -> dict[str, Any]:
        raw = file.file.read()
        try:
            res = profile_svc.add_resume(
                raw,
                file_name=file.filename or "resume.pdf",
                label=label,
                tags=tags,
                is_default=is_default,
                storage_dir=resumes_dir,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, **res}

    @app.get("/api/resumes/{resume_id}/file")
    def download_resume_file(resume_id: int) -> FileResponse:
        resume = profile_svc.get_resume(resume_id)
        if resume is None:
            raise HTTPException(status_code=404, detail="resume not found")
        raw_path = Path(resume["file_path"])
        try:
            resolved = raw_path.resolve()
            base_dir = resumes_dir.resolve()
        except OSError as exc:
            raise HTTPException(status_code=404, detail="resume file unavailable") from exc

        if not resolved.is_relative_to(base_dir):
            raise HTTPException(status_code=403, detail="resume file path outside storage directory")
        if not resolved.is_file():
            raise HTTPException(status_code=404, detail="resume file missing on disk")
        try:
            sha = validate_pdf(resolved)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"invalid resume PDF: {exc}") from exc
        if resume.get("file_sha256") and sha != resume["file_sha256"]:
            raise HTTPException(status_code=409, detail="resume PDF checksum mismatch")

        return FileResponse(
            path=str(resolved),
            media_type="application/pdf",
            filename=resume.get("file_name") or resolved.name,
        )

    @app.post("/api/resumes/{resume_id}/default")
    def set_default_resume(resume_id: int) -> dict[str, Any]:
        try:
            resume = profile_svc.set_default_resume(resume_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"ok": True, "resume": resume}

    @app.delete("/api/resumes/{resume_id}")
    def delete_resume(resume_id: int) -> dict[str, Any]:
        deleted = profile_svc.delete_resume(resume_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="resume not found")
        return {"ok": True, "deleted": True, "resume_id": resume_id}

    # ---------------- Jobs ----------------

    @app.get("/api/jobs")
    def list_jobs(
        stage: str | None = Query(default=None),
        channel: str | None = Query(default=None),
        location: str | None = Query(default=None),
        min_score: float | None = Query(default=None),
        q: str | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        return jobs_svc.list_jobs(
            stage=stage,
            channel=channel,
            location=location,
            min_score=min_score,
            query=q,
            limit=limit,
            offset=offset,
        )

    @app.post("/api/jobs/import")
    def import_jobs(payload: JobsImportRequest) -> dict[str, Any]:
        if payload.jobs is not None:
            res = jobs_svc.import_jobs(
                payload.jobs, fmt="json", source_type=payload.source_type
            )
        elif payload.raw_text is not None and payload.raw_text.strip():
            res = jobs_svc.import_jobs(
                payload.raw_text,
                fmt=payload.format or "auto",
                source_type=payload.source_type,
            )
        else:
            raise HTTPException(
                status_code=400, detail="provide either 'jobs' list or non-empty 'raw_text'"
            )
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail="; ".join(res.get("errors", [])) or "import failed")
        return res

    @app.post("/api/jobs/stage")
    def update_jobs_stage(payload: JobsStageRequest) -> dict[str, Any]:
        if not payload.job_ids:
            raise HTTPException(status_code=400, detail="job_ids must not be empty")
        res = jobs_svc.update_job_stage(
            payload.job_ids, payload.stage, trigger="user", note=payload.note
        )
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=res.get("message", "invalid stage"))
        return res

    @app.patch("/api/jobs/{job_id}")
    def patch_job(job_id: int, payload: JobPatchRequest) -> dict[str, Any]:
        res = jobs_svc.update_job(
            job_id,
            notes=payload.notes,
            apply_email=payload.apply_email,
            apply_url=payload.apply_url,
            email_subject_rule=payload.email_subject_rule,
            location=payload.location,
            channel=payload.channel,
            stage=payload.stage,
        )
        if not res.get("ok"):
            err = res.get("error", "")
            status_code = 404 if err == "job_not_found" else 400
            raise HTTPException(status_code=status_code, detail=res.get("message", err))
        return res

    @app.get("/api/jobs/{job_id}/events")
    def get_job_events(job_id: int) -> dict[str, Any]:
        job = jobs_svc.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        events = jobs_svc.get_job_events(job_id)
        return {"ok": True, "job": job, "events": events}

    # ---------------- Applications ----------------

    @app.get("/api/applications")
    def list_applications(
        status: str = Query(default=""),
        channel: str = Query(default=""),
        job_id: int | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        apps = app_pipeline.list_applications(
            status=status, channel=channel, job_id=job_id, limit=limit
        )
        return {"ok": True, "count": len(apps), "applications": apps}

    @app.post("/api/applications/drafts")
    def create_application_drafts(payload: DraftBatchRequest) -> dict[str, Any]:
        if payload.drafts is not None:
            items = [d.model_dump() for d in payload.drafts]
        elif payload.job_id is not None:
            items = [
                {
                    "job_id": payload.job_id,
                    "recipient_email": payload.recipient_email or "",
                    "recipient_evidence": payload.recipient_evidence or "",
                    "subject": payload.subject or "",
                    "body": payload.body or "",
                    "resume_id": payload.resume_id,
                    "email_account_id": payload.email_account_id,
                }
            ]
        else:
            raise HTTPException(status_code=400, detail="drafts list is required")

        if not items:
            raise HTTPException(status_code=400, detail="drafts list must not be empty")
        return app_pipeline.create_drafts(items)

    @app.patch("/api/applications/{application_id}")
    def patch_application(
        application_id: int, payload: ApplicationPatchRequest
    ) -> dict[str, Any]:
        fields_set = payload.model_fields_set
        res = app_pipeline.update_draft(
            application_id,
            recipient_email=payload.recipient_email,
            recipient_evidence=payload.recipient_evidence,
            subject=payload.subject,
            body=payload.body,
            resume_id=payload.resume_id if "resume_id" in fields_set else UNSET,
            email_account_id=(
                payload.email_account_id if "email_account_id" in fields_set else UNSET
            ),
        )
        if not res.get("ok"):
            err = res.get("error", "")
            status_code = 404 if err == "application_not_found" else 400
            raise HTTPException(
                status_code=status_code,
                detail=res.get("message") or err or "unable to update application",
            )
        return res

    @app.post("/api/applications/approve")
    def approve_applications(payload: ApplicationIdsRequest) -> dict[str, Any]:
        if not payload.application_ids:
            raise HTTPException(status_code=400, detail="application_ids must not be empty")
        return app_pipeline.approve_applications(payload.application_ids)

    @app.post("/api/applications/send")
    def send_applications(payload: SendApplicationsRequest) -> dict[str, Any]:
        if payload.confirm is not True:
            raise HTTPException(
                status_code=400,
                detail="explicit confirm=true is required before sending emails",
            )
        return app_pipeline.send_approved(payload.application_ids)

    @app.post("/api/applications/{application_id}/resolve-uncertain")
    def resolve_uncertain_application(
        application_id: int, payload: ResolveUncertainRequest
    ) -> dict[str, Any]:
        res = app_pipeline.resolve_uncertain(application_id, payload.action)
        if not res.get("ok"):
            err = res.get("error", "")
            status_code = 404 if err == "application_not_found" else 400
            raise HTTPException(
                status_code=status_code, detail=res.get("message") or err
            )
        return res

    @app.post("/api/applications/mark-portal")
    def mark_portal_applied(payload: MarkPortalRequest) -> dict[str, Any]:
        res = app_pipeline.mark_portal_applied(
            payload.job_id, resume_id=payload.resume_id, note=payload.note
        )
        if not res.get("ok"):
            err = res.get("error", "")
            status_code = 404 if "not_found" in err else 400
            raise HTTPException(
                status_code=status_code, detail=res.get("message") or err
            )
        return res

    # ---------------- Email Accounts & Inbox Sync ----------------

    @app.get("/api/email/presets")
    def list_email_presets(address: str | None = Query(default=None)) -> dict[str, Any]:
        items = [
            {
                "key": p.key,
                "label": p.label,
                "domains": list(p.domains),
                "incoming": {
                    "host": p.incoming.host,
                    "port": p.incoming.port,
                    "security": p.incoming.security,
                },
                "outgoing": {
                    "host": p.outgoing.host,
                    "port": p.outgoing.port,
                    "security": p.outgoing.security,
                },
                "auth_method": p.auth.method,
                "verification": p.verification,
                "source_url": p.source_url,
                "setup_note": p.setup_note,
            }
            for p in PRESETS.values()
        ]
        detected = preset_for_address(address).key if address and preset_for_address(address) else None
        return {"ok": True, "presets": items, "detected": detected}

    @app.get("/api/email/accounts")
    def list_email_accounts() -> dict[str, Any]:
        return {"ok": True, "accounts": email_svc.list_accounts()}

    @app.post("/api/email/accounts")
    def setup_email_account(payload: EmailAccountSetupRequest) -> dict[str, Any]:
        incoming = dict(payload.incoming or {})
        if payload.imap_host is not None:
            incoming.setdefault("host", payload.imap_host)
        if payload.imap_port is not None:
            incoming.setdefault("port", payload.imap_port)
        if payload.imap_security is not None:
            incoming.setdefault("security", payload.imap_security)

        outgoing = dict(payload.outgoing or {})
        if payload.smtp_host is not None:
            outgoing.setdefault("host", payload.smtp_host)
        if payload.smtp_port is not None:
            outgoing.setdefault("port", payload.smtp_port)
        if payload.smtp_security is not None:
            outgoing.setdefault("security", payload.smtp_security)

        res = email_svc.setup_account(
            payload.address,
            preset=payload.preset,
            incoming=incoming or None,
            outgoing=outgoing or None,
            auth_method=payload.auth_method,
            credential_ref=payload.credential_ref,
            secret=payload.secret,
            backend=payload.backend,
            is_default=payload.is_default,
        )
        if not res.get("ok"):
            raise HTTPException(
                status_code=400, detail=res.get("message") or res.get("error", "setup failed")
            )
        return res

    @app.post("/api/email/doctor")
    def email_doctor(payload: EmailDoctorRequest | None = None) -> dict[str, Any]:
        account_id = payload.account_id if payload is not None else None
        return email_svc.doctor(account_id)

    @app.delete("/api/email/accounts/{account_id}")
    def delete_email_account(account_id: int) -> dict[str, Any]:
        res = email_svc.disconnect(account_id)
        if not res.get("ok"):
            raise HTTPException(status_code=404, detail="email account not found")
        return res

    @app.post("/api/email/sync")
    def sync_inbox(payload: EmailSyncRequest | None = None) -> dict[str, Any]:
        account_id = payload.account_id if payload is not None else None
        limit = payload.limit if payload is not None else 50
        return email_svc.sync_inbox(account_id, limit=limit)

    @app.get("/api/email/reviews")
    def list_email_reviews(
        status: str = Query(default="PENDING"),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        reviews = email_svc.list_reviews(status=status, limit=limit)
        return {"ok": True, "count": len(reviews), "reviews": reviews}

    @app.post("/api/email/reviews/{review_id}/resolve")
    def resolve_email_review(
        review_id: int, payload: ResolveEmailReviewRequest
    ) -> dict[str, Any]:
        res = email_svc.resolve_email_review(
            review_id,
            payload.action,
            job_id=payload.job_id,
            new_stage=payload.new_stage,
        )
        if not res.get("ok"):
            err = res.get("error", "")
            status_code = 404 if "not_found" in err else 400
            raise HTTPException(
                status_code=status_code, detail=res.get("message") or err
            )
        return res

    # ---------------- Settings ----------------

    @app.get("/api/settings")
    def get_settings() -> dict[str, Any]:
        return app_pipeline.get_settings()

    @app.put("/api/settings")
    def update_settings(payload: SettingsUpdateRequest) -> dict[str, Any]:
        res = app_pipeline.update_settings(
            daily_send_limit=payload.daily_send_limit,
            send_interval_seconds=payload.send_interval_seconds,
        )
        if not res.get("ok"):
            raise HTTPException(
                status_code=400, detail=res.get("message") or res.get("error", "invalid settings")
            )
        return res

    return app
