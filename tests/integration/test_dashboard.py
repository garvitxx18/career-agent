"""Dashboard + apply coordinator with a fake assisted window (no browser, no network, no model)."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any, ClassVar

import pytest
from fastapi.testclient import TestClient

from career_agent.browser.assisted import AssistedOutcome
from career_agent.dashboard.app import create_dashboard
from career_agent.dashboard.coordinator import SESSIONS, ApplyCoordinator, apply_target
from career_agent.domain.enums import Actor, AutomationPermission, Mode
from career_agent.domain.models import Job
from career_agent.domain.profile import load_profile
from career_agent.persistence.sqlite import SqliteStore
from career_agent.pipeline import refresh
from career_agent.workflows.discovery import JOBS, DiscoveryService
from career_agent.workflows.service import APPLICATIONS, ApplicationService, SettingsService
from tests.discovery_helpers import company
from tests.integration.test_discovery_service import Clock, FakeAdapter, posting

ROOT = Path(__file__).resolve().parents[2]
PROFILE = load_profile(ROOT / "tests" / "fixtures" / "profile_example.yaml")


class FakeSession:
    outcomes: ClassVar[list[AssistedOutcome]] = []
    opened: ClassVar[list[tuple[str, frozenset[str]]]] = []

    def __init__(self, url: str, allowed: frozenset[str]) -> None:
        self.url, self.allowed = url, allowed
        FakeSession.opened.append((url, allowed))

    async def run(self) -> AssistedOutcome:
        return FakeSession.outcomes.pop(0)


class Rig:
    def __init__(self, tmp_path: Path, **company_kw: Any) -> None:
        self.store = SqliteStore(tmp_path / "state.db")
        self.acme = company("acme", **company_kw)
        self.adapter = FakeAdapter(
            [
                posting(1, title="Backend Engineer", desc="Java Spring Kafka"),
                posting(2, title="Platform Engineer", desc="Go Kafka"),
            ]
        )
        self.disc = DiscoveryService(self.store, [self.acme], {"greenhouse": self.adapter}, clock=Clock())
        refresh(self.store, self.disc, {"acme": self.acme}, PROFILE, None, 0, date(2026, 12, 14))
        self.settings = SettingsService(self.store)
        self.apps = ApplicationService(self.store)
        self.resumes: list[str] = []
        FakeSession.outcomes, FakeSession.opened = [], []

        def prepare(job: Job, app_id: str) -> tuple[Path, str]:
            self.resumes.append(app_id)
            f = tmp_path / f"{app_id}.pdf"
            f.write_bytes(b"%PDF fake")
            return f, "sha"

        self.coord = ApplyCoordinator(
            self.store,
            self.apps,
            self.settings,
            self.job,
            {"acme": self.acme},
            prepare,
            lambda url, allowed, job, comp, pdf, sha: FakeSession(url, allowed),
            background=False,
        )
        app = create_dashboard(self.store, self.settings, self.coord, self.disc, {"acme": "Acme"}, self.job)
        self.client = TestClient(app, base_url="http://127.0.0.1")

    def job(self, job_id: str) -> Job | None:
        doc = self.store.get(JOBS, job_id)
        return Job.model_validate(doc) if doc else None

    def job_ids(self) -> list[str]:
        return sorted(d["job_id"] for d in self.store.list_where(JOBS, "company_id", "acme"))

    def csrf(self) -> str:
        m = re.search(r'name="csrf" value="([^"]+)"', self.client.get("/").text)
        assert m
        return m.group(1)

    def post(self, path: str, **data: str) -> Any:
        return self.client.post(path, data={"csrf": self.csrf(), **data}, follow_redirects=False)


def test_apply_needs_assisted_mode(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    r = rig.post(f"/apply/{rig.job_ids()[0]}")
    assert "mode_discovery_only" in r.headers["location"]
    assert FakeSession.opened == [] and rig.store.list_where(APPLICATIONS, "candidate_id", "owner") == []


def test_apply_confirmed_flow_and_no_second_application(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.settings.update(Actor.OWNER, mode=Mode.ASSISTED)
    jid = rig.job_ids()[0]
    FakeSession.outcomes = [
        AssistedOutcome("CONFIRMED", {"confirmation_page": "x/thanks", "phrase": "Thank you for applying"}, filled=7)
    ]
    r = rig.post(f"/apply/{jid}")
    assert r.status_code == 303 and "/applications/" in r.headers["location"]
    url, allowed = FakeSession.opened[0]
    assert url.startswith("https://job-boards.greenhouse.io/acmegh/jobs/") and "job-boards.greenhouse.io" in allowed
    apps = rig.store.list_where(APPLICATIONS, "candidate_id", "owner")
    assert [a["state"] for a in apps] == ["SUBMISSION_CONFIRMED"]
    page = rig.client.get(r.headers["location"]).text
    assert "Thank you for applying" in page and "Open the application window" not in page

    r2 = rig.post(f"/apply/{jid}")
    assert "already%20applied" in r2.headers["location"]
    assert len(FakeSession.opened) == 1 and len(rig.resumes) == 1


def test_closed_without_confirmation_must_be_answered_before_reopening(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.settings.update(Actor.OWNER, mode=Mode.ASSISTED)
    jid = rig.job_ids()[0]
    FakeSession.outcomes = [AssistedOutcome("CLOSED_UNCONFIRMED", pages_seen=3, left_for_owner=["Why us?"])]
    loc = rig.post(f"/apply/{jid}").headers["location"]
    app_id = loc.split("/applications/")[1].split("?")[0]
    assert "Did you submit it?" in rig.client.get(f"/applications/{app_id}").text

    blocked = rig.post(f"/apply/{jid}")
    assert "Tell%20me%20whether%20you%20submitted" in blocked.headers["location"]
    assert len(FakeSession.opened) == 1

    rig.post(f"/applications/{app_id}/answer", submitted="no")
    FakeSession.outcomes = [AssistedOutcome("CLOSED_UNCONFIRMED", pages_seen=1)]
    rig.post(f"/apply/{jid}")
    assert len(FakeSession.opened) == 2  # reopened after "No"

    rig.post(f"/applications/{app_id}/answer", submitted="yes")
    assert rig.store.get(APPLICATIONS, app_id)["state"] == "SUBMISSION_CONFIRMED"  # type: ignore[index]
    assert "owner_answer" in rig.store.get(SESSIONS, app_id)  # type: ignore[operator]


def test_stop_switch_blocks_apply(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.settings.update(Actor.OWNER, mode=Mode.ASSISTED)
    rig.post("/settings/pause", paused="true")
    r = rig.post(f"/apply/{rig.job_ids()[0]}")
    assert "kill_switch_engaged" in r.headers["location"] and FakeSession.opened == []


def test_denied_company_is_never_filled(tmp_path: Path) -> None:
    rig = Rig(tmp_path, application_automation_permission=AutomationPermission.DENIED)
    rig.settings.update(Actor.OWNER, mode=Mode.ASSISTED)
    r = rig.post(f"/apply/{rig.job_ids()[0]}")
    assert "automation_denied" in r.headers["location"] and FakeSession.opened == []


@pytest.mark.parametrize("bad", ["csrf", "origin"])
def test_forms_reject_other_sites(tmp_path: Path, bad: str) -> None:
    rig = Rig(tmp_path)
    data = {"csrf": "wrong" if bad == "csrf" else rig.csrf(), "paused": "true"}
    headers = {"origin": "https://evil.example"} if bad == "origin" else {}
    r = rig.client.post("/settings/pause", data=data, headers=headers, follow_redirects=False)
    assert r.status_code == 403 and not rig.settings.get().paused


def test_mode_cannot_be_set_to_auto_from_the_dashboard(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    assert rig.post("/settings/mode", mode="AUTHORIZED_AUTO").status_code == 400


def test_job_text_is_escaped(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.adapter.postings.append(posting(3, title="<script>alert(1)</script> Engineer", desc="Java Kafka"))
    refresh(rig.store, rig.disc, {"acme": rig.acme}, PROFILE, None, 0, date(2026, 12, 14))
    jid = next(j for j in rig.job_ids() if "script" in (rig.job(j).title if rig.job(j) else ""))  # type: ignore[union-attr]
    page = rig.client.get(f"/jobs/{jid}").text
    assert "<script>alert(1)</script>" not in page and "&lt;script&gt;alert(1)&lt;/script&gt;" in page


def test_apply_target_for_feeds() -> None:
    job = Job.model_validate(
        {
            "job_id": "j",
            "company_id": "acme",
            "canonical_key": "k",
            "title": "t",
            "content_hash": "h",
            "fingerprint": "f",
            "first_seen_at": "2026-12-14T00:00:00Z",
            "last_seen_at": "2026-12-14T00:00:00Z",
            "sources": [
                {
                    "source_key": "lever:cred:abc-123",
                    "feed_key": "lever:cred",
                    "kind": "lever_api",
                    "posting_id": "abc-123",
                    "source_url": "https://api.lever.co/v0/postings/cred",
                    "first_seen_at": "2026-12-14T00:00:00Z",
                    "last_seen_at": "2026-12-14T00:00:00Z",
                }
            ],
        }
    )
    target = apply_target(job, company("acme"))
    assert target is not None and target[0] == "https://jobs.lever.co/cred/abc-123/apply"
