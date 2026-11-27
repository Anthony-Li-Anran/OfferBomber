"""Company discovery with real source verification.

Search results are candidates only. A company is marked VERIFIED only after its
careers/ATS endpoint is fetched and returns parseable job data. Search snippets
are never treated as proof of a live job source.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlsplit

from ..discovery.base import normalize_key
from ..discovery.http import HttpFetcher, SourceFetchError
from ..discovery.official import OfficialCareersSource, detect_ats, looks_like_careers_url
from ..discovery.search_source import QueryBuilder, SearchEngineSource, SearchProviderConfig
from ..search_profile import JobSearchProfile


@dataclass
class DiscoveredCompany:
    name: str
    careers_url: str
    platform: str
    board_token: str = ""
    verified: bool = False
    evidence: str = ""
    source: str = ""
    verification_status: str = "UNVERIFIED"
    job_count: int = 0

    def as_dict(self) -> dict:
        return {
            "name": self.name, "careers_url": self.careers_url,
            "platform": self.platform, "board_token": self.board_token,
            "verified": self.verified, "verification_status": self.verification_status,
            "job_count": self.job_count, "evidence": self.evidence, "source": self.source,
        }


@dataclass
class CompanyDiscoveryResult:
    candidates: list[DiscoveredCompany] = field(default_factory=list)
    verified: list[DiscoveredCompany] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "candidates": len(self.candidates),
            "verified_companies": [c.as_dict() for c in self.verified],
            "unverified_companies": [
                c.as_dict() for c in self.candidates if not c.verified
            ],
            "queries": self.queries,
            "errors": self.errors[:50],
        }


class CompanyDiscoveryService:
    def __init__(self, fetcher: HttpFetcher, search_config: SearchProviderConfig) -> None:
        self.fetcher = fetcher
        self.search = SearchEngineSource(fetcher, search_config)
        self.official = OfficialCareersSource(fetcher)

    async def _verify(self, candidate: DiscoveredCompany) -> None:
        try:
            jobs = await self.official.fetch(candidate.careers_url, candidate.name)
        except (SourceFetchError, ValueError) as exc:
            candidate.verified = False
            candidate.verification_status = "FAILED"
            candidate.evidence = json.dumps({
                "source_url": candidate.careers_url,
                "error": f"{type(exc).__name__}: {exc}",
                "checked_at": datetime.now(timezone.utc).isoformat(),
            }, ensure_ascii=False)
            return
        if not jobs:
            candidate.verified = False
            candidate.verification_status = "FAILED"
            candidate.evidence = json.dumps({
                "source_url": candidate.careers_url, "job_count": 0,
                "checked_at": datetime.now(timezone.utc).isoformat(),
            }, ensure_ascii=False)
            return
        candidate.verified = True
        candidate.verification_status = "VERIFIED"
        candidate.job_count = len(jobs)
        candidate.evidence = json.dumps({
            "source_url": candidate.careers_url,
            "platform": candidate.platform,
            "job_count": len(jobs),
            "sample_external_ids": [j.external_id for j in jobs[:5]],
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }, ensure_ascii=False)

    async def discover(
        self,
        profile: JobSearchProfile,
        *,
        max_companies: int = 20,
        site_hint: str = "",
    ) -> CompanyDiscoveryResult:
        result = CompanyDiscoveryResult()
        query = QueryBuilder.build(
            target_titles=profile.target_titles, skills=profile.skills,
            locations=profile.locations,
            employment_types=[str(x) for x in profile.employment_types],
            industries=profile.industries,
            languages=[str(x) for x in profile.languages],
            site_hint=site_hint,
        )
        if not query:
            result.errors.append("profile has no search dimensions set; cannot build query")
            return result
        result.queries.append(query)
        try:
            raw_jobs = await self.search.search(query)
        except SourceFetchError as exc:
            result.errors.append(f"search failed: {exc}")
            return result

        seen: set[str] = set()
        for raw in raw_jobs:
            url = raw.official_url or ""
            key = normalize_key(urlsplit(url).netloc)
            if not key or key in seen:
                continue
            seen.add(key)
            if profile.is_excluded_company(raw.company):
                continue
            ats = detect_ats(url)
            if ats:
                platform, token = ats
                candidate = DiscoveredCompany(
                    name=raw.company or token, careers_url=url,
                    platform=platform, board_token=token,
                    source="search_engine",
                )
            elif looks_like_careers_url(url):
                candidate = DiscoveredCompany(
                    name=raw.company or key, careers_url=url,
                    platform="official_careers", board_token=url,
                    source="search_engine",
                )
            else:
                continue
            await self._verify(candidate)
            result.candidates.append(candidate)
            if len(result.candidates) >= max_companies:
                break
        result.verified = [c for c in result.candidates if c.verified]
        return result
