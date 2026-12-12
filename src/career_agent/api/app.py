"""Private control plane (charter §10).

M01: health, settings / kill switch, registry. M02: jobs inbox, manual import, discovery runs.
Local-only until owner authentication (IAP / Cloud Run IAM) is wired in (M06/M07);
create_app refuses to build a non-local app without an explicit auth dependency.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from career_agent.adapters.discovery.ashby import AshbyAdapter
from career_agent.adapters.discovery.base import DiscoveryAdapter
from career_agent.adapters.discovery.greenhouse import GreenhouseAdapter
from career_agent.adapters.discovery.http import SafeFetcher
from career_agent.adapters.discovery.lever import LeverAdapter
from career_agent.config import Settings
from career_agent.domain.enums import Actor
from career_agent.domain.models import Company, Job, SystemSettings
from career_agent.domain.registry import load_registry
from career_agent.persistence.base import DocumentStore
from career_agent.persistence.memory import InMemoryStore
from career_agent.workflows.discovery import DiscoveryService, ImportStatus
from career_agent.workflows.service import SettingsService


class PauseRequest(BaseModel):
    paused: bool


class ImportRequest(BaseModel):
    url: str = Field(max_length=2048)
    title: str | None = Field(default=None, max_length=300)
    location: str | None = Field(default=None, max_length=200)


class ImportResponse(BaseModel):
    status: str
    job_id: str | None
    detail: str


class RunResponse(BaseModel):
    company_id: str
    status: str
    feed_key: str | None
    detail: str
    postings: int
    counts: dict[str, int]
    closed: list[str]


def _local_owner() -> Actor:
    return Actor.OWNER


def default_adapters(fetcher: SafeFetcher | None = None) -> dict[str, DiscoveryAdapter]:
    fetcher = fetcher or SafeFetcher()
    return {"greenhouse": GreenhouseAdapter(fetcher), "lever": LeverAdapter(fetcher), "ashby": AshbyAdapter(fetcher)}


def create_app(
    settings: Settings | None = None,
    store: DocumentStore | None = None,
    owner_auth: Callable[..., Any] | None = None,
    adapters: dict[str, DiscoveryAdapter] | None = None,
) -> FastAPI:
    settings = settings or Settings()
    if settings.env != "local" and owner_auth is None:
        raise RuntimeError("non-local deployments require an owner authentication dependency")
    auth = owner_auth or _local_owner
    store = store or InMemoryStore()
    settings_svc = SettingsService(store)
    companies = load_registry(settings.registry_path)
    discovery = DiscoveryService(store, companies, adapters if adapters is not None else default_adapters())

    app = FastAPI(title="Career Agent control plane", docs_url=None if settings.env != "local" else "/docs")

    def owner(actor: Actor = Depends(auth)) -> Actor:  # noqa: B008
        if actor is not Actor.OWNER:
            raise HTTPException(status_code=403, detail="owner only")
        return actor

    @app.get("/health")
    def health() -> dict[str, str]:
        s = settings_svc.get()
        return {"status": "ok", "mode": str(s.mode), "paused": str(s.paused).lower()}

    @app.get("/settings", response_model=SystemSettings)
    def get_settings(actor: Actor = Depends(owner)) -> SystemSettings:  # noqa: B008
        return settings_svc.get()

    @app.post("/settings/pause", response_model=SystemSettings)
    def pause(body: PauseRequest, actor: Actor = Depends(owner)) -> SystemSettings:  # noqa: B008
        return settings_svc.pause(actor) if body.paused else settings_svc.resume(actor)

    @app.get("/companies", response_model=list[Company])
    def list_companies(actor: Actor = Depends(owner)) -> list[Company]:  # noqa: B008
        return companies

    @app.get("/jobs", response_model=list[Job])
    def list_jobs(
        company_id: str | None = None,
        include_closed: bool = False,
        actor: Actor = Depends(owner),  # noqa: B008
    ) -> list[Job]:
        return discovery.jobs(company_id, open_only=not include_closed)

    @app.get("/jobs/{job_id}", response_model=Job)
    def get_job(job_id: str, actor: Actor = Depends(owner)) -> Job:  # noqa: B008
        job = discovery.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="job not found")
        return job

    @app.post("/jobs/import", response_model=ImportResponse)
    def import_job(body: ImportRequest, actor: Actor = Depends(owner)) -> ImportResponse:  # noqa: B008
        result = discovery.import_url(body.url, title=body.title, location=body.location)
        if result.status is ImportStatus.FAILED:
            raise HTTPException(status_code=422, detail=result.detail)
        return ImportResponse(status=str(result.status), job_id=result.job_id, detail=result.detail)

    @app.post("/discovery/run/{company_id}", response_model=RunResponse)
    def run_discovery(company_id: str, actor: Actor = Depends(owner)) -> RunResponse:  # noqa: B008
        r = discovery.run_company(company_id)
        return RunResponse(
            company_id=r.company_id,
            status=str(r.status),
            feed_key=r.feed_key,
            detail=r.detail,
            postings=r.postings,
            counts=dict(r.counts),
            closed=r.closed,
        )

    return app
