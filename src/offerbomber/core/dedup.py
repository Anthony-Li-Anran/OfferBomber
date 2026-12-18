"""Chinese-safe job deduplication and text/URL normalization utilities."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from difflib import SequenceMatcher
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from offerbomber.storage.models import Job

_DESCRIPTION_PREFIX_LEN = 1200
_SIMILARITY_THRESHOLD = 0.88
_TRACKING_PREFIXES = ("utm_", "fbclid", "gclid", "ref", "source")


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in {"script", "style"}:
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style"} and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            stripped = data.strip()
            if stripped:
                self._parts.append(stripped)

    def get_text(self) -> str:
        return " ".join(self._parts)


def strip_html(value: str | None) -> str:
    """Convert HTML to readable plain text; returns '' for empty input."""
    if not value:
        return ""
    parser = _HTMLTextExtractor()
    parser.feed(value)
    parser.close()
    return parser.get_text()


def normalize_whitespace(value: str | None) -> str:
    return re.sub(r"\s+", " ", (value or "")).strip()


def normalize_url(value: str | None) -> str:
    """Canonicalize a URL for dedup: lowercase host, drop tracking params/fragment."""
    if not value:
        return ""
    parts = urlsplit(value.strip())
    if not parts.scheme or not parts.netloc:
        return value.strip().rstrip("/")
    host = parts.netloc.lower()
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if not k.lower().startswith(_TRACKING_PREFIXES)
    ]
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), host, path, urlencode(sorted(query)), ""))


def normalize_key(value: str | None) -> str:
    """Unicode-safe key normalization for dedup and filters.

    NFKC folds width/compatibility variants, casefold handles non-ASCII case,
    punctuation becomes a separator, and CJK characters are preserved. Whitespace
    *inside a CJK run* is removed so "字节 跳动" matches "字节跳动"; English word
    boundaries and distinct Chinese names are never collapsed.
    """
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", str(value)).casefold()
    parts: list[str] = []
    for char in text:
        category = unicodedata.category(char)
        if category[0] in {"L", "M", "N"}:
            parts.append(char)
        else:
            parts.append(" ")
    collapsed = re.sub(r"\s+", " ", "".join(parts)).strip()
    return re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", collapsed)


def sha256_of(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(p or "" for p in parts).encode("utf-8")).hexdigest()


def _prefix(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()[:_DESCRIPTION_PREFIX_LEN]


def compute_dedup_key(
    company: str,
    title: str,
    location: str | None = "",
    apply_url: str | None = "",
    external_id: str | None = "",
    source_type: str | None = "",
    description: str | None = "",
) -> str:
    """Deterministic SHA-256 key so distinct jobs never collide on uq_job_dedup_key."""
    src = (source_type or "").strip().lower()
    ext = (external_id or "").strip()
    if src and ext:
        return sha256_of("ext", src, ext)
    norm_apply_url = normalize_url(apply_url)
    if norm_apply_url:
        return sha256_of("url", norm_apply_url)
    return sha256_of(
        "desc",
        normalize_key(company),
        normalize_key(title),
        normalize_key(location),
        sha256_of(_prefix(description)),
    )


@dataclass(frozen=True)
class JobCandidate:
    title: str
    company: str
    location: str | None = None
    apply_url: str | None = None
    source_url: str | None = None
    external_id: str | None = None
    source_type: str = ""
    description: str = ""


@dataclass(frozen=True)
class DedupResult:
    job: Job | None
    reason: str


def _as_candidate(candidate: JobCandidate | Mapping[str, Any] | Job) -> JobCandidate:
    if isinstance(candidate, JobCandidate):
        return candidate
    if isinstance(candidate, Job):
        return JobCandidate(
            title=candidate.title,
            company=candidate.company,
            location=candidate.location,
            apply_url=candidate.apply_url,
            source_url=candidate.source_url,
            external_id=candidate.external_id,
            source_type=candidate.source_type,
            description=candidate.description,
        )
    return JobCandidate(
        title=str(candidate.get("title") or ""),
        company=str(candidate.get("company") or ""),
        location=candidate.get("location"),
        apply_url=candidate.get("apply_url"),
        source_url=candidate.get("source_url"),
        external_id=candidate.get("external_id"),
        source_type=str(candidate.get("source_type") or ""),
        description=str(candidate.get("description") or ""),
    )


class JobDeduplicator:
    """In-memory index over existing v1 Job rows for deterministic deduplication."""

    def __init__(
        self, session: Session, *, similarity_threshold: float = _SIMILARITY_THRESHOLD
    ) -> None:
        self.threshold = similarity_threshold
        self._by_external: dict[tuple[str, str], Job] = {}
        self._by_apply_url: dict[str, Job] = {}
        self._by_source_url_role: dict[tuple[str, str, str], Job] = {}
        self._by_bucket: dict[tuple[str, str], list[Job]] = {}
        for job in session.execute(select(Job)).scalars().all():
            self._index(job)

    def _index(self, job: Job) -> None:
        src = (job.source_type or "").strip().lower()
        ext = (job.external_id or "").strip()
        if src and ext:
            self._by_external.setdefault((src, ext), job)

        norm_apply_url = normalize_url(job.apply_url)
        if norm_apply_url:
            self._by_apply_url.setdefault(norm_apply_url, job)

        bucket = (normalize_key(job.company), normalize_key(job.title))
        norm_source_url = normalize_url(job.source_url)
        if norm_source_url and bucket[0] and bucket[1]:
            self._by_source_url_role.setdefault((norm_source_url, bucket[0], bucket[1]), job)

        self._by_bucket.setdefault(bucket, []).append(job)

    def find(self, candidate: JobCandidate | Mapping[str, Any] | Job) -> DedupResult:
        item = _as_candidate(candidate)

        src = (item.source_type or "").strip().lower()
        ext = (item.external_id or "").strip()
        if src and ext and (src, ext) in self._by_external:
            return DedupResult(self._by_external[(src, ext)], "same source external id")

        norm_apply_url = normalize_url(item.apply_url)
        if norm_apply_url and norm_apply_url in self._by_apply_url:
            return DedupResult(self._by_apply_url[norm_apply_url], "same normalized apply_url")

        bucket = (normalize_key(item.company), normalize_key(item.title))
        norm_source_url = normalize_url(item.source_url)
        if not norm_apply_url and norm_source_url and bucket[0] and bucket[1]:
            key = (norm_source_url, bucket[0], bucket[1])
            if key in self._by_source_url_role:
                return DedupResult(
                    self._by_source_url_role[key], "same source_url and company/title"
                )

        cand_loc = normalize_key(item.location)
        cand_desc = _prefix(item.description)
        for existing in self._by_bucket.get(bucket, []):
            if normalize_key(existing.location) != cand_loc:
                continue
            sim = SequenceMatcher(None, _prefix(existing.description), cand_desc).ratio()
            if sim >= self.threshold:
                return DedupResult(
                    existing, f"same title/company, description similarity {sim:.2f}"
                )

        return DedupResult(None, "new job")

    def add(self, job: Job) -> None:
        self._index(job)
