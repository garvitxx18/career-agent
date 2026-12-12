"""Greenhouse Job Board API (public GETs only).

Docs: https://docs.greenhouse.io/job-board.html (verified 2026-12-13).
List:   GET https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true
Single: GET https://boards-api.greenhouse.io/v1/boards/{token}/jobs/{id}
Application POST needs the employer's key: never used.
"""

from __future__ import annotations

from typing import Any

from career_agent.adapters.discovery.base import (
    Posting,
    Workplace,
    clean_requisition,
    html_to_text,
    parse_ts,
    verified_url,
    workplace_from_text,
)
from career_agent.adapters.discovery.http import FetchError, SafeFetcher
from career_agent.domain.enums import AdapterStatus
from career_agent.domain.models import Company

API = "https://boards-api.greenhouse.io/v1/boards"
HOSTED = frozenset({"job-boards.greenhouse.io", "boards.greenhouse.io", "job-boards.eu.greenhouse.io"})


class GreenhouseAdapter:
    ats = "greenhouse"

    def __init__(self, fetcher: SafeFetcher) -> None:
        self._fetch = fetcher

    @staticmethod
    def _tenant(company: Company) -> str:
        if not company.ats_tenant:
            raise FetchError(AdapterStatus.UNSUPPORTED, f"{company.company_id} has no Greenhouse board token")
        return company.ats_tenant

    def list_postings(self, company: Company) -> list[Posting]:
        token = self._tenant(company)
        url = f"{API}/{token}/jobs"
        data = self._fetch.get_json(url, params={"content": "true"})
        jobs = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(jobs, list):
            raise FetchError(AdapterStatus.PORTAL_CHANGED, "greenhouse response missing 'jobs' list")
        return [parse_job(j, company, token, url) for j in jobs]

    def get_posting(self, company: Company, posting_id: str) -> Posting:
        token = self._tenant(company)
        if not posting_id.isdigit():
            raise FetchError(AdapterStatus.UNSUPPORTED, "greenhouse posting ids are numeric")
        url = f"{API}/{token}/jobs/{posting_id}"
        data = self._fetch.get_json(url)
        if not isinstance(data, dict):
            raise FetchError(AdapterStatus.PORTAL_CHANGED, "greenhouse job response is not an object")
        return parse_job(data, company, token, url)


def parse_job(job: dict[str, Any], company: Company, token: str, source_url: str) -> Posting:
    try:
        posting_id = str(job["id"])
        title = str(job["title"]).strip()
    except (KeyError, TypeError) as e:
        raise FetchError(AdapterStatus.PORTAL_CHANGED, "greenhouse job missing id/title") from e
    location = (job.get("location") or {}).get("name") if isinstance(job.get("location"), dict) else None
    locations = [s.strip() for s in str(location).split(";") if s.strip()] if location else []
    requisition = clean_requisition(job.get("requisition_id"))
    internal = job.get("internal_job_id")
    # Same requisition (or same internal job) posted in several places -> one canonical job.
    group_key = f"req:{requisition}" if requisition else f"gh-internal:{internal or posting_id}"
    departments = job.get("departments") or []
    department = departments[0].get("name") if departments and isinstance(departments[0], dict) else None
    description = html_to_text(job.get("content"), escaped=True)
    metadata_text = " ".join(
        str(m.get("value")) for m in job.get("metadata") or [] if isinstance(m, dict) and m.get("value")
    )
    workplace = workplace_from_text(location, metadata_text)
    if workplace is Workplace.UNKNOWN:
        workplace = workplace_from_text(description[:1500])
    url = job.get("absolute_url")
    return Posting(
        ats="greenhouse",
        tenant=token,
        posting_id=posting_id,
        group_key=group_key,
        requisition_id=requisition,
        title=title,
        locations=locations,
        workplace=workplace,
        department=department,
        official_url=verified_url(url, company, HOSTED),
        apply_url=verified_url(url, company, HOSTED),
        description_text=description,
        posted_at=parse_ts(job.get("first_published")),
        updated_at=parse_ts(job.get("updated_at")),
        source_url=source_url,
    )
