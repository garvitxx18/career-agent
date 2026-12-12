"""Manual URL import parsing (charter §5 Tier C). Parsing only: never fetches the URL.

Known ATS URL shapes are mapped to (ats, tenant, posting id) so the job can be
fetched from the documented listing API instead. Anything else becomes a manual
job (owner-supplied metadata) or a pending-registry item.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit, urlunsplit

from career_agent.adapters.discovery.http import UrlRejected
from career_agent.domain.models import Company

_GH_HOSTS = {"job-boards.greenhouse.io", "boards.greenhouse.io", "job-boards.eu.greenhouse.io"}
_LEVER_HOSTS = {"jobs.lever.co", "jobs.eu.lever.co"}
_ASHBY_HOSTS = {"jobs.ashbyhq.com"}
_GH_PATH = re.compile(r"^/([A-Za-z0-9_-]+)/jobs/(\d+)/?$")
_UUID_PATH = re.compile(r"^/([A-Za-z0-9_.-]+)/([0-9a-fA-F-]{36})(?:/(?:apply|application))?/?$")
_VENDOR = {"greenhouse": {"GREENHOUSE", "GREENHOUSE_EU"}, "lever": {"LEVER"}, "ashby": {"ASHBY"}}


@dataclass(frozen=True)
class ManualRef:
    url: str  # normalized (no fragment)
    host: str
    company: Company | None
    ats: str | None = None
    tenant: str | None = None
    posting_id: str | None = None


def normalize_url(url: str) -> tuple[str, str]:
    url = url.strip()
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise UrlRejected("only https job URLs are accepted")
    if parts.username or parts.password:
        raise UrlRejected("credentials in URL are not allowed")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host or "." not in host:
        raise UrlRejected("URL has no valid host")
    if len(url) > 2048:
        raise UrlRejected("URL too long")
    return urlunsplit(("https", host, parts.path or "/", parts.query, "")), host


def _by_tenant(companies: list[Company], ats: str, tenant: str) -> Company | None:
    for c in companies:
        if c.ats_vendor in _VENDOR[ats] and (c.ats_tenant or "").lower() == tenant.lower():
            return c
    return None


def _by_host(companies: list[Company], host: str) -> Company | None:
    for c in companies:
        if host in {h.lower() for h in c.allowed_destinations}:
            return c
    return None


def parse_job_url(url: str, companies: list[Company]) -> ManualRef:
    norm, host = normalize_url(url)
    parts = urlsplit(norm)

    if host in _GH_HOSTS and (m := _GH_PATH.match(parts.path)):
        tenant, pid = m.groups()
        return ManualRef(norm, host, _by_tenant(companies, "greenhouse", tenant), "greenhouse", tenant, pid)
    if host in _LEVER_HOSTS and (m := _UUID_PATH.match(parts.path)):
        tenant, pid = m.groups()
        return ManualRef(norm, host, _by_tenant(companies, "lever", tenant), "lever", tenant, pid.lower())
    if host in _ASHBY_HOSTS and (m := _UUID_PATH.match(parts.path)):
        tenant, pid = m.groups()
        return ManualRef(norm, host, _by_tenant(companies, "ashby", tenant), "ashby", tenant, pid.lower())

    company = _by_host(companies, host)
    gh_jid = parse_qs(parts.query).get("gh_jid", [None])[0]
    if company and gh_jid and gh_jid.isdigit() and company.ats_vendor in _VENDOR["greenhouse"] and company.ats_tenant:
        return ManualRef(norm, host, company, "greenhouse", company.ats_tenant, gh_jid)
    return ManualRef(norm, host, company)
