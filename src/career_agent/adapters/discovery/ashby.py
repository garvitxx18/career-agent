"""Ashby public job posting API (GET only).

Docs: https://developers.ashbyhq.com/docs/public-job-posting-api (verified 2026-12-13).
List: GET https://api.ashbyhq.com/posting-api/job-board/{name}
No single-posting endpoint is documented, so get_posting filters the board.
No registry company is verified on Ashby yet (M00): adapter is fixture-tested only.
"""

from __future__ import annotations

from typing import Any

from career_agent.adapters.discovery.base import (
    Posting,
    Workplace,
    html_to_text,
    parse_ts,
    verified_url,
    workplace_from_text,
)
from career_agent.adapters.discovery.http import FetchError, SafeFetcher
from career_agent.domain.enums import AdapterStatus
from career_agent.domain.models import Company

API = "https://api.ashbyhq.com/posting-api/job-board"
HOSTED = frozenset({"jobs.ashbyhq.com"})
_WORKPLACE = {"remote": Workplace.REMOTE, "hybrid": Workplace.HYBRID, "onsite": Workplace.ONSITE}


class AshbyAdapter:
    ats = "ashby"

    def __init__(self, fetcher: SafeFetcher) -> None:
        self._fetch = fetcher

    @staticmethod
    def _board(company: Company) -> str:
        if not company.ats_tenant:
            raise FetchError(AdapterStatus.UNSUPPORTED, f"{company.company_id} has no Ashby board name")
        return company.ats_tenant

    def list_postings(self, company: Company) -> list[Posting]:
        board = self._board(company)
        url = f"{API}/{board}"
        data = self._fetch.get_json(url, params={"includeCompensation": "false"})
        jobs = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(jobs, list):
            raise FetchError(AdapterStatus.PORTAL_CHANGED, "ashby response missing 'jobs' list")
        return [parse_job(j, company, board, url) for j in jobs if j.get("isListed", True)]

    def get_posting(self, company: Company, posting_id: str) -> Posting:
        for posting in self.list_postings(company):
            if posting.posting_id == posting_id:
                return posting
        raise FetchError(AdapterStatus.UNSUPPORTED, "posting not listed on the Ashby board")


def parse_job(j: dict[str, Any], company: Company, board: str, source_url: str) -> Posting:
    try:
        posting_id = str(j["id"])
        title = str(j["title"]).strip()
    except (KeyError, TypeError) as e:
        raise FetchError(AdapterStatus.PORTAL_CHANGED, "ashby job missing id/title") from e
    locations = [str(j["location"]).strip()] if j.get("location") else []
    for sec in j.get("secondaryLocations") or []:
        loc = sec.get("location") if isinstance(sec, dict) else None
        if loc:
            locations.append(str(loc).strip())
    workplace = _WORKPLACE.get(str(j.get("workplaceType", "")).lower())
    if workplace is None:
        workplace = Workplace.REMOTE if j.get("isRemote") else workplace_from_text(*locations)
    return Posting(
        ats="ashby",
        tenant=board,
        posting_id=posting_id,
        group_key=f"ashby:{posting_id}",
        requisition_id=None,
        title=title,
        locations=locations,
        workplace=workplace,
        employment_type=j.get("employmentType"),
        department=j.get("department") or j.get("team"),
        official_url=verified_url(j.get("jobUrl"), company, HOSTED),
        apply_url=verified_url(j.get("applyUrl"), company, HOSTED),
        description_text=j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml")),
        posted_at=parse_ts(j.get("publishedAt")),
        updated_at=None,
        source_url=source_url,
    )
