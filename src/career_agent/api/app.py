"""Private control plane (charter §10). M01 scope: health, settings / kill switch, registry.

Local-only in M01: run with `--host 127.0.0.1`. Owner authentication (IAP or
Cloud Run IAM) is added before any deployment (M06/M07); create_app refuses to
build a non-local app without an explicit auth dependency.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel

from career_agent.config import Settings
from career_agent.domain.enums import Actor
from career_agent.domain.models import Company, SystemSettings
from career_agent.domain.registry import load_registry
from career_agent.persistence.base import DocumentStore
from career_agent.persistence.memory import InMemoryStore
from career_agent.workflows.service import SettingsService


class PauseRequest(BaseModel):
    paused: bool


def _local_owner() -> Actor:
    return Actor.OWNER


def create_app(
    settings: Settings | None = None,
    store: DocumentStore | None = None,
    owner_auth: Callable[..., Any] | None = None,
) -> FastAPI:
    settings = settings or Settings()
    if settings.env != "local" and owner_auth is None:
        raise RuntimeError("non-local deployments require an owner authentication dependency")
    auth = owner_auth or _local_owner
    store = store or InMemoryStore()
    settings_svc = SettingsService(store)

    app = FastAPI(title="Career Agent control plane", docs_url=None if settings.env != "local" else "/docs")

    @app.get("/health")
    def health() -> dict[str, str]:
        s = settings_svc.get()
        return {"status": "ok", "mode": str(s.mode), "paused": str(s.paused).lower()}

    @app.get("/settings", response_model=SystemSettings)
    def get_settings(actor: Actor = Depends(auth)) -> SystemSettings:  # noqa: B008
        return settings_svc.get()

    @app.post("/settings/pause", response_model=SystemSettings)
    def pause(body: PauseRequest, actor: Actor = Depends(auth)) -> SystemSettings:  # noqa: B008
        if actor is not Actor.OWNER:
            raise HTTPException(status_code=403, detail="owner only")
        return settings_svc.pause(actor) if body.paused else settings_svc.resume(actor)

    @app.get("/companies", response_model=list[Company])
    def companies(actor: Actor = Depends(auth)) -> list[Company]:  # noqa: B008
        return load_registry(settings.registry_path)

    return app
