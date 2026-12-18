"""Recruitment email feedback loop (bilingual classifier and IMAP sync)."""

from __future__ import annotations

from .classifier import CATEGORIES, Classification, EmailClassifier
from .sync import STAGE_RANK, InboxSyncService

__all__ = [
    "CATEGORIES",
    "STAGE_RANK",
    "Classification",
    "EmailClassifier",
    "InboxSyncService",
]
