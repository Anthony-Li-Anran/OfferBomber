"""Domestic job ingestion, Chinese-safe deduplication, matching, and stage tracking."""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from offerbomber.applications.email_provider import is_valid_email
from offerbomber.core.dedup import (
    JobCandidate,
    JobDeduplicator,
    compute_dedup_key,
    normalize_whitespace,
    strip_html,
)
from offerbomber.storage.models import Job, Resume, StatusEvent

STAGES: tuple[str, ...] = (
    "NEW",
    "SHORTLISTED",
    "APPLIED",
    "ASSESSMENT",
    "INTERVIEW",
    "OFFER",
    "REJECTED",
    "ARCHIVED",
)
_STAGE_SET = set(STAGES)

_EMAIL_SEARCH_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_URL_SEARCH_RE = re.compile(r"https?://[^\s,;)>\]]+")

_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "title": ("title", "岗位", "职位", "职位名称", "岗位名称", "role", "position"),
    "company": ("company", "公司", "公司名称", "企业", "企业名称"),
    "location": ("location", "城市", "地点", "工作地点", "city"),
    "job_type": ("job_type", "type", "类型", "职位类型", "岗位类型"),
    "channel": ("channel", "渠道", "投递方式", "投递渠道"),
    "apply_email": ("apply_email", "email", "邮箱", "投递邮箱", "hr_email", "recruitment_email"),
    "apply_url": ("apply_url", "url", "链接", "网申链接", "投递链接", "official_url"),
    "email_subject_rule": ("email_subject_rule", "subject_rule", "邮件主题格式", "主题格式", "邮件格式"),
    "description": ("description", "jd", "描述", "岗位描述", "职位描述", "岗位职责"),
    "source_type": ("source_type", "source", "来源"),
    "source_url": ("source_url", "来源链接", "原帖链接"),
    "external_id": ("external_id", "id", "job_id"),
    "notes": ("notes", "note", "备注", "recipient_evidence"),
}


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def infer_channel(
    apply_email: str | None = None,
    apply_url: str | None = None,
    explicit_channel: str | None = None,
) -> str:
    """Determine consistent delivery channel ('email' | 'portal' | 'both')."""
    email = (apply_email or "").strip()
    url = (apply_url or "").strip()
    has_email = is_valid_email(email)
    has_url = bool(url)
    exp = (explicit_channel or "").strip().lower()

    if exp == "both" and has_email and has_url:
        return "both"
    if exp == "email" and has_email:
        return "email"
    if exp == "portal" and (has_url or not has_email):
        return "portal"

    if has_email and has_url:
        return "both"
    if has_email:
        return "email"
    return "portal"


def _pick_alias(mapping: Mapping[str, Any], target: str) -> Any:
    for key in _FIELD_ALIASES[target]:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    lower_map = {str(k).strip().lower(): v for k, v in mapping.items()}
    for key in _FIELD_ALIASES[target]:
        if key.lower() in lower_map and lower_map[key.lower()] is not None:
            return lower_map[key.lower()]
    return None


def _clean_str(value: Any) -> str:
    if value is None:
        return ""
    return normalize_whitespace(str(value))


def _clean_multiline(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if "<" in text and ">" in text:
        stripped = strip_html(text)
        if stripped:
            return stripped
    return text


def _looks_like_csv_header(first_line: str) -> bool:
    if "," not in first_line:
        return False
    cols = {col.strip().strip("\ufeff").lower() for col in first_line.split(",")}
    known = {alias.lower() for aliases in _FIELD_ALIASES.values() for alias in aliases}
    return len(cols & known) >= 2


def _parse_text_blocks(raw_text: str) -> list[dict[str, Any]]:
    text = raw_text.strip()
    if not text:
        return []
    blocks = [b.strip() for b in re.split(r"\r?\n\s*(?:---+|===+)\s*\r?\n|\r?\n\s*\r?\n+", text) if b.strip()]
    items: list[dict[str, Any]] = []
    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        item: dict[str, Any] = {"description": block}
        emails = _EMAIL_SEARCH_RE.findall(block)
        urls = _URL_SEARCH_RE.findall(block)
        if emails:
            item["apply_email"] = emails[0]
        if urls:
            item["apply_url"] = urls[0]

        for line in lines:
            m = re.match(
                r"^(公司|企业|company|岗位|职位|title|role|地点|城市|location|city|"
                r"邮箱|投递邮箱|email|链接|网申链接|url|主题|主题格式|邮件主题格式|subject_rule)\s*[:：]\s*(.+)$",
                line,
                re.IGNORECASE,
            )
            if not m:
                continue
            label = m.group(1).strip().lower()
            val = m.group(2).strip()
            if label in {"公司", "企业", "company"}:
                item["company"] = val
            elif label in {"岗位", "职位", "title", "role"}:
                item["title"] = val
            elif label in {"地点", "城市", "location", "city"}:
                item["location"] = val
            elif label in {"邮箱", "投递邮箱", "email"}:
                found = _EMAIL_SEARCH_RE.search(val)
                item["apply_email"] = found.group(0) if found else val
            elif label in {"链接", "网申链接", "url"}:
                found = _URL_SEARCH_RE.search(val)
                item["apply_url"] = found.group(0) if found else val
            elif label in {"主题", "主题格式", "邮件主题格式", "subject_rule"}:
                item["email_subject_rule"] = val

        if not item.get("company") or not item.get("title"):
            header = lines[0]
            # Strip trailing emails/URLs from header guess
            header_clean = _URL_SEARCH_RE.sub("", _EMAIL_SEARCH_RE.sub("", header)).strip(" -|/,，")
            for sep in (" - ", " | ", " — ", " / ", " · "):
                if sep in header_clean:
                    left, right = [p.strip() for p in header_clean.split(sep, 1)]
                    if left and right:
                        item.setdefault("company", left)
                        item.setdefault("title", right)
                        break
            if (not item.get("company") or not item.get("title")) and "@" in header_clean:
                parts = [p.strip() for p in header_clean.split("@", 1)]
                if len(parts) == 2 and parts[0] and parts[1]:
                    item.setdefault("title", parts[0])
                    item.setdefault("company", parts[1])
            if not item.get("title") and header_clean:
                item["title"] = header_clean[:200]
            if not item.get("company") and item.get("apply_email"):
                item["company"] = item["apply_email"].split("@")[-1].split(".")[0]
        items.append(item)
    return items


class JobsService:
    """Manage job imports, Chinese-safe dedup, matching scores, and stage transitions."""

    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    @staticmethod
    def _job_dict(row: Job, resume_labels: Mapping[int, str] | None = None) -> dict[str, Any]:
        rec_label = ""
        if row.recommended_resume_id is not None and resume_labels is not None:
            rec_label = resume_labels.get(row.recommended_resume_id, "")
        return {
            "id": row.id,
            "title": row.title,
            "company": row.company,
            "location": row.location or "",
            "job_type": row.job_type or "",
            "channel": row.channel,
            "apply_email": row.apply_email or "",
            "apply_url": row.apply_url or "",
            "email_subject_rule": row.email_subject_rule or "",
            "description": row.description,
            "source_type": row.source_type,
            "source_url": row.source_url or "",
            "external_id": row.external_id or "",
            "dedup_key": row.dedup_key,
            "match_score": row.match_score,
            "match_reason": row.match_reason or "",
            "recommended_resume_id": row.recommended_resume_id,
            "recommended_resume_label": rec_label,
            "stage": row.stage,
            "notes": row.notes or "",
            "created_at": row.created_at.isoformat() if row.created_at else "",
            "updated_at": row.updated_at.isoformat() if row.updated_at else "",
        }

    def _resume_label_map(self, session: Session) -> dict[int, str]:
        rows = session.execute(select(Resume.id, Resume.label)).all()
        return {int(rid): str(lbl) for rid, lbl in rows}

    def _parse_input(
        self,
        items_or_path_or_text: list[dict[str, Any]] | str | Path,
        *,
        fmt: str,
    ) -> tuple[list[Any], str, list[str]]:
        errors: list[str] = []
        if isinstance(items_or_path_or_text, list):
            return items_or_path_or_text, fmt if fmt != "auto" else "json", errors

        raw_text = ""
        resolved_fmt = fmt.lower().strip() or "auto"
        is_file = False

        if isinstance(items_or_path_or_text, Path):
            if not items_or_path_or_text.is_file():
                raise FileNotFoundError(f"job source file not found: {items_or_path_or_text}")
            raw_text = items_or_path_or_text.read_text(encoding="utf-8-sig")
            is_file = True
            if resolved_fmt == "auto":
                suffix = items_or_path_or_text.suffix.lower()
                if suffix == ".json":
                    resolved_fmt = "json"
                elif suffix == ".csv":
                    resolved_fmt = "csv"
                else:
                    resolved_fmt = "text"
        else:
            raw_input = str(items_or_path_or_text)
            stripped = raw_input.strip()
            if (
                stripped
                and len(stripped) < 512
                and "\n" not in stripped
                and "\r" not in stripped
                and not stripped.startswith(("{", "["))
            ):
                try:
                    candidate_path = Path(stripped)
                    if candidate_path.is_file():
                        raw_text = candidate_path.read_text(encoding="utf-8-sig")
                        is_file = True
                        if resolved_fmt == "auto":
                            suffix = candidate_path.suffix.lower()
                            if suffix == ".json":
                                resolved_fmt = "json"
                            elif suffix == ".csv":
                                resolved_fmt = "csv"
                            else:
                                resolved_fmt = "text"
                except OSError:
                    pass
            if not is_file:
                raw_text = raw_input.lstrip("\ufeff")

        if resolved_fmt == "auto":
            s = raw_text.lstrip()
            if s.startswith(("{", "[")):
                resolved_fmt = "json"
            elif s and _looks_like_csv_header(s.splitlines()[0]):
                resolved_fmt = "csv"
            else:
                resolved_fmt = "text"

        if resolved_fmt == "json":
            try:
                parsed = json.loads(raw_text)
            except ValueError as exc:
                return [], "json", [f"invalid JSON: {exc}"]
            if isinstance(parsed, dict) and isinstance(parsed.get("jobs"), list):
                return parsed["jobs"], "json", errors
            if isinstance(parsed, dict):
                return [parsed], "json", errors
            if isinstance(parsed, list):
                return parsed, "json", errors
            return [], "json", ["JSON root must be an array or object with 'jobs' list"]

        if resolved_fmt == "csv":
            reader = csv.DictReader(io.StringIO(raw_text.lstrip("\ufeff")))
            if not reader.fieldnames:
                return [], "csv", ["CSV header is empty"]
            return [dict(row) for row in reader], "csv", errors

        if resolved_fmt == "text":
            return _parse_text_blocks(raw_text), "text", errors

        return [], resolved_fmt, [f"unsupported import format: {fmt}"]

    def import_jobs(
        self,
        items_or_path_or_text: list[dict[str, Any]] | str | Path,
        *,
        fmt: str = "auto",
        source_type: str = "manual",
    ) -> dict[str, Any]:
        items, detected_fmt, parse_errors = self._parse_input(items_or_path_or_text, fmt=fmt)
        effective_source = source_type or detected_fmt or "manual"
        errors = list(parse_errors)
        created = merged = skipped = 0
        job_ids: list[int] = []

        if parse_errors and not items:
            return {
                "ok": False,
                "total": 0,
                "created": 0,
                "merged": 0,
                "skipped": 0,
                "errors": errors,
                "job_ids": [],
            }

        with self.sessions() as session:
            dedup = JobDeduplicator(session)
            for idx, raw_item in enumerate(items):
                if not isinstance(raw_item, Mapping):
                    skipped += 1
                    errors.append(f"row {idx}: expected object/dict, got {type(raw_item).__name__}")
                    continue

                title = _clean_str(_pick_alias(raw_item, "title"))
                company = _clean_str(_pick_alias(raw_item, "company"))
                if not title or not company:
                    skipped += 1
                    errors.append(f"row {idx}: missing required title or company")
                    continue

                location = _clean_str(_pick_alias(raw_item, "location")) or None
                job_type = _clean_str(_pick_alias(raw_item, "job_type")) or None
                raw_email = _clean_str(_pick_alias(raw_item, "apply_email"))
                apply_email = raw_email if is_valid_email(raw_email) else None
                apply_url = _clean_str(_pick_alias(raw_item, "apply_url")) or None
                explicit_channel = _clean_str(_pick_alias(raw_item, "channel")) or None
                email_subject_rule = _clean_str(_pick_alias(raw_item, "email_subject_rule")) or None
                description = _clean_multiline(_pick_alias(raw_item, "description"))
                item_source = _clean_str(_pick_alias(raw_item, "source_type")) or effective_source
                source_url = _clean_str(_pick_alias(raw_item, "source_url")) or None
                external_id = _clean_str(_pick_alias(raw_item, "external_id")) or None
                notes = _clean_multiline(_pick_alias(raw_item, "notes")) or None

                channel = infer_channel(apply_email, apply_url, explicit_channel)
                candidate = JobCandidate(
                    title=title,
                    company=company,
                    location=location,
                    apply_url=apply_url,
                    source_url=source_url,
                    external_id=external_id,
                    source_type=item_source,
                    description=description,
                )
                match = dedup.find(candidate)
                if match.job is not None:
                    existing = match.job
                    if not existing.location and location:
                        existing.location = location
                    if not existing.job_type and job_type:
                        existing.job_type = job_type
                    if not existing.apply_email and apply_email:
                        existing.apply_email = apply_email
                    if not existing.apply_url and apply_url:
                        existing.apply_url = apply_url
                    if not existing.email_subject_rule and email_subject_rule:
                        existing.email_subject_rule = email_subject_rule
                    if not existing.source_url and source_url:
                        existing.source_url = source_url
                    if not existing.external_id and external_id:
                        existing.external_id = external_id
                    if not existing.notes and notes:
                        existing.notes = notes
                    if len(description) > len(existing.description or ""):
                        existing.description = description
                    merged_channel = infer_channel(
                        existing.apply_email,
                        existing.apply_url,
                        None if existing.channel != channel else existing.channel,
                    )
                    if existing.channel != "both" and merged_channel != existing.channel:
                        existing.channel = merged_channel
                    existing.updated_at = _now()
                    merged += 1
                    job_ids.append(existing.id)
                    continue

                dedup_key = compute_dedup_key(
                    company=company,
                    title=title,
                    location=location or "",
                    apply_url=apply_url or "",
                    external_id=external_id or "",
                    source_type=item_source,
                    description=description,
                )
                # Guard against rare uq_job_dedup_key collision if two distinct jobs
                # somehow produce the same fallback hash without matching JobDeduplicator.
                collision = session.execute(
                    select(Job).where(Job.dedup_key == dedup_key)
                ).scalar_one_or_none()
                if collision is not None:
                    dedup_key = compute_dedup_key(
                        company=company,
                        title=title,
                        location=f"{location or ''}:{idx}:{source_url or ''}",
                        apply_url="",
                        external_id="",
                        source_type="",
                        description=f"{description}\n{source_url or ''}",
                    )

                now = _now()
                job = Job(
                    title=title,
                    company=company,
                    location=location,
                    job_type=job_type,
                    channel=channel,
                    apply_email=apply_email,
                    apply_url=apply_url,
                    email_subject_rule=email_subject_rule,
                    description=description,
                    source_type=item_source,
                    source_url=source_url,
                    external_id=external_id,
                    dedup_key=dedup_key,
                    stage="NEW",
                    notes=notes,
                    created_at=now,
                    updated_at=now,
                )
                session.add(job)
                session.flush()
                dedup.add(job)
                session.add(
                    StatusEvent(
                        job_id=job.id,
                        from_stage=None,
                        to_stage="NEW",
                        trigger="system",
                        note=f"imported:{item_source}",
                        created_at=now,
                    )
                )
                created += 1
                job_ids.append(job.id)

            session.commit()

        return {
            "ok": True,
            "total": len(items),
            "created": created,
            "merged": merged,
            "skipped": skipped,
            "errors": errors,
            "job_ids": job_ids,
        }

    def list_jobs(
        self,
        *,
        stage: str | None = None,
        channel: str | None = None,
        location: str | None = None,
        min_score: float | None = None,
        query: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        with self.sessions() as session:
            stmt = select(Job)
            if stage and stage.strip():
                stmt = stmt.where(Job.stage == stage.strip().upper())
            if channel and channel.strip():
                stmt = stmt.where(Job.channel == channel.strip().lower())
            if location and location.strip():
                stmt = stmt.where(Job.location.ilike(f"%{location.strip()}%"))
            if min_score is not None:
                stmt = stmt.where(Job.match_score.is_not(None), Job.match_score >= float(min_score))
            if query and query.strip():
                pattern = f"%{query.strip()}%"
                stmt = stmt.where(
                    or_(
                        Job.title.ilike(pattern),
                        Job.company.ilike(pattern),
                        Job.description.ilike(pattern),
                        Job.match_reason.ilike(pattern),
                        Job.location.ilike(pattern),
                    )
                )

            total = int(session.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0)
            rows = (
                session.execute(
                    stmt.order_by(Job.match_score.desc().nullslast(), Job.id.desc())
                    .offset(max(0, int(offset)))
                    .limit(max(1, min(int(limit), 500)))
                )
                .scalars()
                .all()
            )
            labels = self._resume_label_map(session)
            items = [self._job_dict(row, labels) for row in rows]
            return {"ok": True, "total": total, "count": len(items), "jobs": items}

    def get_job(self, job_id: int) -> dict[str, Any] | None:
        with self.sessions() as session:
            row = session.get(Job, job_id)
            if row is None:
                return None
            labels = self._resume_label_map(session)
            return self._job_dict(row, labels)

    def get_job_events(self, job_id: int) -> list[dict[str, Any]]:
        with self.sessions() as session:
            rows = (
                session.execute(
                    select(StatusEvent)
                    .where(StatusEvent.job_id == job_id)
                    .order_by(StatusEvent.created_at.asc(), StatusEvent.id.asc())
                )
                .scalars()
                .all()
            )
            return [
                {
                    "id": row.id,
                    "job_id": row.job_id,
                    "from_stage": row.from_stage,
                    "to_stage": row.to_stage,
                    "trigger": row.trigger,
                    "note": row.note or "",
                    "created_at": row.created_at.isoformat() if row.created_at else "",
                }
                for row in rows
            ]

    def update_job(
        self,
        job_id: int,
        *,
        notes: str | None = None,
        apply_email: str | None = None,
        apply_url: str | None = None,
        email_subject_rule: str | None = None,
        location: str | None = None,
        channel: str | None = None,
        stage: str | None = None,
    ) -> dict[str, Any]:
        with self.sessions() as session:
            row = session.get(Job, job_id)
            if row is None:
                return {"ok": False, "error": "job_not_found", "message": f"job {job_id} not found"}

            if apply_email is not None:
                cleaned_email = apply_email.strip()
                if cleaned_email and not is_valid_email(cleaned_email):
                    return {"ok": False, "error": "invalid_email", "message": "invalid apply_email"}
                row.apply_email = cleaned_email or None
            if apply_url is not None:
                row.apply_url = apply_url.strip() or None
            if notes is not None:
                row.notes = notes
            if email_subject_rule is not None:
                row.email_subject_rule = email_subject_rule.strip() or None
            if location is not None:
                row.location = location.strip() or None

            if channel is not None and channel.strip():
                row.channel = infer_channel(row.apply_email, row.apply_url, channel)
            elif apply_email is not None or apply_url is not None:
                row.channel = infer_channel(row.apply_email, row.apply_url, None)

            if stage is not None and stage.strip():
                target = stage.strip().upper()
                if target not in _STAGE_SET:
                    return {"ok": False, "error": "invalid_stage", "message": f"invalid stage: {target}"}
                if row.stage != target:
                    prev = row.stage
                    row.stage = target
                    session.add(
                        StatusEvent(
                            job_id=row.id,
                            from_stage=prev,
                            to_stage=target,
                            trigger="user",
                            note="updated via job edit",
                            created_at=_now(),
                        )
                    )

            row.updated_at = _now()
            session.commit()
            session.refresh(row)
            labels = self._resume_label_map(session)
            return {"ok": True, "job": self._job_dict(row, labels)}

    def update_job_matches(self, updates: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        updated = 0
        errors: list[str] = []
        with self.sessions() as session:
            for idx, item in enumerate(updates):
                try:
                    job_id = int(item["job_id"])
                except (KeyError, TypeError, ValueError):
                    errors.append(f"item {idx}: missing or invalid job_id")
                    continue
                row = session.get(Job, job_id)
                if row is None:
                    errors.append(f"job {job_id}: not found")
                    continue

                raw_score = item.get("match_score")
                if raw_score is not None:
                    try:
                        score = float(raw_score)
                    except (TypeError, ValueError):
                        errors.append(f"job {job_id}: invalid match_score")
                        continue
                    if not (0.0 <= score <= 100.0):
                        errors.append(f"job {job_id}: match_score must be between 0 and 100")
                        continue
                    row.match_score = score

                if "match_reason" in item and item["match_reason"] is not None:
                    row.match_reason = str(item["match_reason"])

                if "recommended_resume_id" in item:
                    rec_id = item["recommended_resume_id"]
                    if rec_id is None or rec_id == "":
                        row.recommended_resume_id = None
                    else:
                        try:
                            rid = int(rec_id)
                        except (TypeError, ValueError):
                            errors.append(f"job {job_id}: invalid recommended_resume_id")
                            continue
                        if session.get(Resume, rid) is None:
                            errors.append(f"job {job_id}: resume {rid} not found")
                            continue
                        row.recommended_resume_id = rid

                row.updated_at = _now()
                updated += 1
            session.commit()
        return {"ok": True, "updated": updated, "errors": errors}

    def update_job_stage(
        self,
        job_ids: Sequence[int],
        to_stage: str,
        *,
        trigger: str = "user",
        note: str = "",
    ) -> dict[str, Any]:
        target = (to_stage or "").strip().upper()
        if target not in _STAGE_SET:
            return {
                "ok": False,
                "error": "invalid_stage",
                "message": f"invalid stage: {to_stage}; expected one of {STAGES}",
                "updated": 0,
                "stage": target,
                "errors": [f"invalid stage: {to_stage}"],
            }

        updated = 0
        errors: list[str] = []
        now = _now()
        with self.sessions() as session:
            for raw_id in job_ids:
                try:
                    job_id = int(raw_id)
                except (TypeError, ValueError):
                    errors.append(f"invalid job_id: {raw_id}")
                    continue
                row = session.get(Job, job_id)
                if row is None:
                    errors.append(f"job {job_id}: not found")
                    continue
                if row.stage != target:
                    prev = row.stage
                    row.stage = target
                    row.updated_at = now
                    session.add(
                        StatusEvent(
                            job_id=row.id,
                            from_stage=prev,
                            to_stage=target,
                            trigger=trigger,
                            note=note or None,
                            created_at=now,
                        )
                    )
                    updated += 1
            session.commit()

        return {"ok": True, "updated": updated, "stage": target, "errors": errors}
