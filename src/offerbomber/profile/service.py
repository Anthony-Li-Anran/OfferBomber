"""Personal profile quick-copy card and 1-N PDF resume library service."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from offerbomber.profile.pdf import PDFDocument, PDFTextExtractor, PyMuPDFExtractor
from offerbomber.storage.models import Resume, UserProfile

_STR_PROFILE_FIELDS = (
    "name",
    "phone",
    "email",
    "school",
    "major",
    "degree",
    "graduation_year",
    "self_intro",
)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _parse_str_list(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return []
        if stripped.startswith("["):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, list):
                    return [str(item).strip() for item in parsed if str(item).strip()]
            except ValueError:
                pass
        return [part.strip() for part in re.split(r"[,，\n]", stripped) if part.strip()]
    if isinstance(raw, (list, tuple, set)):
        return [str(item).strip() for item in raw if str(item).strip()]
    return []


def _parse_links(raw: Any) -> dict[str, str]:
    if raw is None:
        return {}
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return {}
        try:
            parsed = json.loads(stripped)
        except ValueError as exc:
            raise ValueError("links must be a JSON object") from exc
        raw = parsed
    if not isinstance(raw, Mapping):
        raise ValueError("links must be a mapping")  # noqa: TRY004
    return {
        str(k).strip(): str(v).strip()
        for k, v in raw.items()
        if str(k).strip() and v is not None
    }


def sanitize_filename(file_name: str) -> str:
    normalized = (file_name or "").replace("\\", "/")
    name = Path(normalized).name.strip()
    if not name or name in {".", ".."}:
        return "resume.pdf"
    return name


class ProfileService:
    """Manage singleton local user profile and 1-N PDF resume library."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        *,
        resumes_dir: str | Path | None = None,
        extractor: PDFTextExtractor | None = None,
    ) -> None:
        self.sessions = sessions
        self.resumes_dir = Path(resumes_dir) if resumes_dir is not None else None
        self.extractor: PDFTextExtractor = extractor or PyMuPDFExtractor()

    # ---------------- user profile ----------------

    def _get_or_create_profile(self, session: Session) -> UserProfile:
        row = session.get(UserProfile, 1)
        if row is None:
            row = session.execute(select(UserProfile).order_by(UserProfile.id).limit(1)).scalar_one_or_none()
        if row is None:
            row = UserProfile(id=1, updated_at=_now())
            session.add(row)
            session.flush()
        return row

    @staticmethod
    def _profile_dict(row: UserProfile) -> dict[str, Any]:
        try:
            roles = _parse_str_list(row.target_roles)
        except ValueError:
            roles = []
        try:
            cities = _parse_str_list(row.target_cities)
        except ValueError:
            cities = []
        try:
            links = _parse_links(row.links)
        except ValueError:
            links = {}
        return {
            "id": row.id,
            "name": row.name,
            "phone": row.phone,
            "email": row.email,
            "school": row.school,
            "major": row.major,
            "degree": row.degree,
            "graduation_year": row.graduation_year,
            "target_roles": roles,
            "target_cities": cities,
            "self_intro": row.self_intro,
            "links": links,
            "updated_at": row.updated_at.isoformat() if row.updated_at else "",
        }

    def get_profile(self) -> dict[str, Any]:
        with self.sessions() as session:
            row = self._get_or_create_profile(session)
            session.commit()
            return self._profile_dict(row)

    def update_profile(self, data: Mapping[str, Any]) -> dict[str, Any]:
        with self.sessions() as session:
            row = self._get_or_create_profile(session)
            for field in _STR_PROFILE_FIELDS:
                if field in data and data[field] is not None:
                    setattr(row, field, str(data[field]))
            if "target_roles" in data and data["target_roles"] is not None:
                row.target_roles = _json_dumps(_parse_str_list(data["target_roles"]))
            if "target_cities" in data and data["target_cities"] is not None:
                row.target_cities = _json_dumps(_parse_str_list(data["target_cities"]))
            if "links" in data and data["links"] is not None:
                row.links = _json_dumps(_parse_links(data["links"]))
            row.updated_at = _now()
            session.commit()
            session.refresh(row)
            return self._profile_dict(row)

    # ---------------- resume library ----------------

    @staticmethod
    def _resume_dict(row: Resume) -> dict[str, Any]:
        tags = _parse_str_list(row.tags)
        extractable = len((row.extracted_text or "").strip()) >= PyMuPDFExtractor.min_chars_per_page
        return {
            "id": row.id,
            "label": row.label,
            "file_name": row.file_name,
            "file_path": row.file_path,
            "file_sha256": row.file_sha256,
            "extracted_text": row.extracted_text,
            "extractable": extractable,
            "tags": tags,
            "is_default": bool(row.is_default),
            "created_at": row.created_at.isoformat() if row.created_at else "",
        }

    def add_resume(
        self,
        file_path_or_bytes: str | Path | bytes,
        *,
        file_name: str = "",
        label: str = "",
        tags: list[str] | str | None = None,
        is_default: bool = False,
        storage_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        source_path: Path | None = None
        if isinstance(file_path_or_bytes, (bytes, bytearray)):
            raw = bytes(file_path_or_bytes)
            raw_name = file_name or "resume.pdf"
        else:
            source_path = Path(file_path_or_bytes)
            if not source_path.is_file():
                raise FileNotFoundError(f"PDF not found: {source_path}")
            raw = source_path.read_bytes()
            raw_name = file_name or source_path.name

        if not raw.startswith(b"%PDF-"):
            raise ValueError("invalid PDF file: missing %PDF- header")

        safe_name = sanitize_filename(raw_name)
        file_sha256 = hashlib.sha256(raw).hexdigest()

        with self.sessions() as session:
            existing = session.execute(
                select(Resume).where(Resume.file_sha256 == file_sha256)
            ).scalar_one_or_none()
            if existing is not None:
                existing_dict = self._resume_dict(existing)
                return {
                    "duplicate": True,
                    "extractable": existing_dict["extractable"],
                    "resume": existing_dict,
                }

        target_dir = Path(storage_dir) if storage_dir is not None else self.resumes_dir
        if target_dir is not None:
            target_dir.mkdir(parents=True, exist_ok=True)
            dest = target_dir / f"{file_sha256[:12]}_{safe_name}"
            dest.write_bytes(raw)
            stored_path = dest
        elif source_path is not None:
            stored_path = source_path
        else:
            raise ValueError("storage_dir or resumes_dir is required when uploading bytes")

        try:
            doc: PDFDocument = self.extractor.extract(stored_path)
        except Exception as exc:
            if target_dir is not None:
                stored_path.unlink(missing_ok=True)
            raise ValueError(f"invalid or unreadable PDF: {exc}") from exc

        parsed_tags = _parse_str_list(tags)
        effective_label = label.strip() or Path(safe_name).stem

        with self.sessions() as session:
            # Re-check SHA-256 inside the write transaction in case of concurrent adds.
            existing = session.execute(
                select(Resume).where(Resume.file_sha256 == file_sha256)
            ).scalar_one_or_none()
            if existing is not None:
                existing_dict = self._resume_dict(existing)
                return {
                    "duplicate": True,
                    "extractable": existing_dict["extractable"],
                    "resume": existing_dict,
                }

            has_any = session.execute(select(Resume.id).limit(1)).scalar_one_or_none() is not None
            make_default = bool(is_default or not has_any)
            if make_default:
                session.execute(update(Resume).values(is_default=False))

            row = Resume(
                label=effective_label,
                file_name=safe_name,
                file_path=str(stored_path),
                file_sha256=file_sha256,
                extracted_text=doc.text,
                tags=_json_dumps(parsed_tags),
                is_default=make_default,
                created_at=_now(),
            )
            session.add(row)
            session.commit()
            session.refresh(row)
            resume_dict = self._resume_dict(row)
            resume_dict["extractable"] = doc.extractable
            return {
                "duplicate": False,
                "extractable": doc.extractable,
                "resume": resume_dict,
            }

    def list_resumes(self) -> list[dict[str, Any]]:
        with self.sessions() as session:
            rows = session.execute(
                select(Resume).order_by(Resume.is_default.desc(), Resume.id.desc())
            ).scalars().all()
            return [self._resume_dict(row) for row in rows]

    def get_resume(self, resume_id: int) -> dict[str, Any] | None:
        with self.sessions() as session:
            row = session.get(Resume, resume_id)
            return self._resume_dict(row) if row is not None else None

    def set_default_resume(self, resume_id: int) -> dict[str, Any]:
        with self.sessions() as session:
            row = session.get(Resume, resume_id)
            if row is None:
                raise LookupError(f"resume not found: {resume_id}")
            session.execute(update(Resume).values(is_default=False))
            row.is_default = True
            session.commit()
            session.refresh(row)
            return self._resume_dict(row)

    def update_resume(
        self,
        resume_id: int,
        *,
        label: str | None = None,
        tags: list[str] | str | None = None,
        is_default: bool | None = None,
    ) -> dict[str, Any]:
        with self.sessions() as session:
            row = session.get(Resume, resume_id)
            if row is None:
                raise LookupError(f"resume not found: {resume_id}")
            if label is not None and label.strip():
                row.label = label.strip()
            if tags is not None:
                row.tags = _json_dumps(_parse_str_list(tags))
            if is_default is True:
                session.execute(update(Resume).values(is_default=False))
                row.is_default = True
            elif is_default is False:
                row.is_default = False
            session.commit()
            session.refresh(row)
            return self._resume_dict(row)

    def delete_resume(self, resume_id: int) -> bool:
        with self.sessions() as session:
            row = session.get(Resume, resume_id)
            if row is None:
                return False
            was_default = bool(row.is_default)
            stored_path = Path(row.file_path)
            session.delete(row)
            session.flush()
            if was_default:
                newest = session.execute(
                    select(Resume).order_by(Resume.created_at.desc(), Resume.id.desc()).limit(1)
                ).scalar_one_or_none()
                if newest is not None:
                    newest.is_default = True
            session.commit()

        if self.resumes_dir is not None and stored_path.is_file():
            try:
                if stored_path.resolve().is_relative_to(self.resumes_dir.resolve()):
                    stored_path.unlink(missing_ok=True)
            except OSError:
                pass
        return True
