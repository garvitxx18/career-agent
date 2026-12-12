"""Lever Postings API (public GETs only).

Docs: https://github.com/lever/postings-api (verified 2026-12-13).
List:   GET https://api.lever.co/v0/postings/{site}?mode=json&skip=&limit=
Single: GET https://api.lever.co/v0/postings/{site}/{id}
The apply POST needs an employer key: never used.
"""

from __future__ import annotations

from typing import Any

from career_agent.adapters.discovery.base import (
    MAX_DESCRIPTION_CHARS,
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

API = "https://api.lever.co/v0/postings"
HOSTED = frozenset({"jobs.lever.co", "jobs.eu.lever.co"})
PAGE = 100
MAX_PAGES = 50
_WORKPLACE = {"remote": Workplace.REMOTE, "hybrid": Workplace.HYBRID, "onsite": Workplace.ONSITE}


class LeverAdapter:
    ats = "lever"

    def __init__(self, fetcher: SafeFetcher) -> None:
        self._fetch = fetcher

    @staticmethod
    def _site(company: Company) -> str:
        if not company.ats_tenant:
            raise FetchError(AdapterStatus.UNSUPPORTED, f"{company.company_id} has no Lever site")
        return company.ats_tenant

    def list_postings(self, company: Company) -> list[Posting]:
        site = self._site(company)
        url = f"{API}/{site}"
        out: list[Posting] = []
        for page in range(MAX_PAGES):
            data = self._fetch.get_json(url, params={"mode": "json", "skip": str(page * PAGE), "limit": str(PAGE)})
            if not isinstance(data, list):
                raise FetchError(AdapterStatus.PORTAL_CHANGED, "lever response is not a list")
            out.extend(parse_posting(p, company, site, url) for p in data)
            if len(data) < PAGE:
                return out
        raise FetchError(AdapterStatus.RETRYABLE_READ_ERROR, "lever pagination exceeded safety limit")

    def get_posting(self, company: Company, posting_id: str) -> Posting:
        site = self._site(company)
        url = f"{API}/{site}/{posting_id}"
        data = self._fetch.get_json(url)
        if not isinstance(data, dict):
            raise FetchError(AdapterStatus.PORTAL_CHANGED, "lever posting is not an object")
        return parse_posting(data, company, site, url)


def parse_posting(p: dict[str, Any], company: Company, site: str, source_url: str) -> Posting:
    try:
        posting_id = str(p["id"])
        title = str(p["text"]).strip()
    except (KeyError, TypeError) as e:
        raise FetchError(AdapterStatus.PORTAL_CHANGED, "lever posting missing id/text") from e
    cats = p.get("categories") or {}
    all_locations = cats.get("allLocations") or ([cats["location"]] if cats.get("location") else [])
    locations = [str(x).strip() for x in all_locations if str(x).strip()]
    workplace = _WORKPLACE.get(str(p.get("workplaceType", "")).lower()) or workplace_from_text(*locations)
    description = p.get("descriptionPlain") or html_to_text(p.get("description"))
    lists = p.get("lists") or []
    extra = "\n".join(
        f"{li.get('text', '')}\n{html_to_text(li.get('content'))}" for li in lists if isinstance(li, dict)
    )
    full_text = "\n\n".join(t for t in (description, extra, p.get("additionalPlain")) if t)
    return Posting(
        ats="lever",
        tenant=site,
        posting_id=posting_id,
        group_key=f"lever:{posting_id}",
        requisition_id=None,
        title=title,
        locations=locations,
        workplace=workplace,
        employment_type=cats.get("commitment"),
        department=cats.get("department") or cats.get("team"),
        official_url=verified_url(p.get("hostedUrl"), company, HOSTED),
        apply_url=verified_url(p.get("applyUrl"), company, HOSTED),
        description_text=full_text.strip()[:MAX_DESCRIPTION_CHARS],
        posted_at=parse_ts(p.get("createdAt")),
        updated_at=None,
        source_url=source_url,
    )
