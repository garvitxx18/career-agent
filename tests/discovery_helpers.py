"""Shared helpers for discovery tests: mock transport over fixture files, test companies."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from career_agent.adapters.discovery.http import SafeFetcher
from career_agent.domain.enums import DiscoveryPermission
from career_agent.domain.models import Company

FIXTURES = Path(__file__).parent / "fixtures"
SYNTH = FIXTURES / "synthetic"


def load(name: str) -> object:
    return json.loads((SYNTH / name).read_text())


def public_resolver(host: str) -> list[str]:
    return ["93.184.216.34"]  # a public address; tests never hit the network


def fetcher_for(handler) -> SafeFetcher:
    return SafeFetcher(
        transport=httpx.MockTransport(handler), resolver=public_resolver, min_interval_s=0, sleep=lambda s: None
    )


def fixture_router(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    if url.startswith("https://boards-api.greenhouse.io/v1/boards/acmegh/jobs/"):
        jid = int(request.url.path.rsplit("/", 1)[1])
        for j in load("greenhouse_acmegh.json")["jobs"]:  # type: ignore[index]
            if j["id"] == jid:
                return httpx.Response(200, json=j)
        return httpx.Response(404)
    if url.startswith("https://boards-api.greenhouse.io/v1/boards/acmegh/jobs"):
        return httpx.Response(200, json=load("greenhouse_acmegh.json"))
    if url.startswith("https://api.lever.co/v0/postings/acmelever"):
        data = load("lever_acmelever.json")
        skip = int(request.url.params.get("skip", "0"))
        return httpx.Response(200, json=data[skip:] if skip == 0 else [])  # type: ignore[index]
    if url.startswith("https://api.ashbyhq.com/posting-api/job-board/acmeashby"):
        return httpx.Response(200, json=load("ashby_acmeashby.json"))
    return httpx.Response(404)


def company(company_id: str = "acme", **kw: object) -> Company:
    base: dict[str, object] = {
        "company_id": company_id,
        "name": company_id.title(),
        "official_domain": "acme.example",
        "allowed_destinations": ["acme.example", "job-boards.greenhouse.io"],
        "ats_vendor": "GREENHOUSE",
        "ats_tenant": "acmegh",
        "discovery_permission": DiscoveryPermission.DOCUMENTED_PUBLIC_API,
    }
    base.update(kw)
    return Company.model_validate(base)
