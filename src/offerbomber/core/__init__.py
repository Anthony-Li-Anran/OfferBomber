"""Core deterministic job pipeline utilities."""

from __future__ import annotations

from .dedup import (
    DedupResult,
    JobCandidate,
    JobDeduplicator,
    compute_dedup_key,
    normalize_key,
    normalize_url,
    normalize_whitespace,
    sha256_of,
    strip_html,
)

__all__ = [
    "DedupResult",
    "JobCandidate",
    "JobDeduplicator",
    "compute_dedup_key",
    "normalize_key",
    "normalize_url",
    "normalize_whitespace",
    "sha256_of",
    "strip_html",
]
