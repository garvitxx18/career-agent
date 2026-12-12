from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from career_agent.adapters.discovery.base import Posting, Workplace
from career_agent.adapters.discovery.greenhouse import GreenhouseAdapter
from career_agent.adapters.discovery.http import FetchError
from career_agent.api.app import create_app
from career_agent.config import Settings
from career_agent.domain.enums import Actor, AdapterStatus, DiscoveryPermission
from career_agent.persistence.memory import InMemoryStore
from career_agent.workflows.discovery import (
    AUDIT,
    PENDING,
    RUNS,
    DiscoveryService,
    ImportStatus,
    Outcome,
    RunStatus,
)
from career_agent.workflows.service import SettingsService
from tests.discovery_helpers import company, fetcher_for, fixture_router


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 13, 6, 0, tzinfo=UTC)

    def __call__(self):
        return self.t

    def tick(self, hours=6):
        self.t += timedelta(hours=hours)


def posting(pid, title="Backend Engineer", group=None, desc="Java Kafka", locs=("Bengaluru",), req=None):
    return Posting(
        ats="greenhouse",
        tenant="acmegh",
        posting_id=str(pid),
        group_key=group or (f"req:{req}" if req else f"gh-internal:{pid}"),
        requisition_id=req,
        title=title,
        locations=list(locs),
        workplace=Workplace.ONSITE,
        official_url=f"https://job-boards.greenhouse.io/acmegh/jobs/{pid}",
        description_text=desc,
        source_url="https://boards-api.greenhouse.io/v1/boards/acmegh/jobs",
    )


class FakeAdapter:
    ats = "greenhouse"

    def __init__(self, postings=None):
        self.postings = list(postings or [])
        self.error = None
        self.calls = 0

    def list_postings(self, company):
        self.calls += 1
        if self.error:
            raise self.error
        return list(self.postings)

    def get_posting(self, company, posting_id):
        self.calls += 1
        for p in self.postings:
            if p.posting_id == posting_id:
                return p
        raise FetchError(AdapterStatus.UNSUPPORTED, "not found")


GS = company(
    "goldman-sachs",
    ats_vendor="UNKNOWN",
    ats_tenant=None,
    official_domain="goldmansachs.com",
    allowed_destinations=["higher.gs.com"],
    discovery_permission=DiscoveryPermission.ROBOTS_DISALLOWED,
)


@pytest.fixture
def env():
    store, clock = InMemoryStore(), Clock()
    adapter = FakeAdapter([posting(1, req="R1"), posting(2, req="R1", locs=("Pune",)), posting(3, title="SRE")])
    svc = DiscoveryService(store, [company(), GS], {"greenhouse": adapter}, clock)
    return svc, adapter, store, clock


def test_first_run_creates_canonical_jobs_with_provenance(env):
    svc, _adapter, store, _ = env
    r = svc.run_company("acme")
    assert r.status is RunStatus.OK and r.postings == 3
    assert r.counts[Outcome.NEW] == 2  # postings 1 and 2 share requisition R1
    jobs = {j.canonical_key: j for j in svc.jobs("acme")}
    r1 = jobs["req:R1"]
    assert r1.requisition_verified and r1.locations == ["Bengaluru", "Pune"]
    assert [s.source_key for s in r1.sources] == ["greenhouse:acmegh:1", "greenhouse:acmegh:2"]
    assert r1.first_seen_at == r1.last_seen_at and r1.employer_posted_at is None
    assert "no_employer_requisition_id" in jobs["gh-internal:3"].needs_review
    assert len(store.list_where(RUNS, "company_id", "acme")) == 1


def test_rerun_is_idempotent(env):
    svc, *_ = env
    svc.run_company("acme")
    r = svc.run_company("acme")
    assert r.counts == {Outcome.UNCHANGED: 2}
    assert all(j.revision == 1 for j in svc.jobs("acme"))


def test_description_change_bumps_revision(env):
    svc, adapter, _, clock = env
    svc.run_company("acme")
    clock.tick()
    adapter.postings[2] = posting(3, title="SRE", desc="Now with Go")
    r = svc.run_company("acme")
    assert r.counts[Outcome.CHANGED] == 1
    job = next(j for j in svc.jobs("acme") if j.canonical_key == "gh-internal:3")
    assert job.revision == 2 and job.description_changed_at == clock.t and job.description_text == "Now with Go"


def test_closes_only_after_two_consecutive_misses_then_reopens(env):
    svc, adapter, store, _ = env
    svc.run_company("acme")
    sre = posting(3, title="SRE")
    adapter.postings.remove(sre)
    svc.run_company("acme")
    assert len(svc.jobs("acme")) == 2, "one miss must not close"
    r = svc.run_company("acme")
    assert len(r.closed) == 1 and len(svc.jobs("acme")) == 1
    closed = svc.get_job(r.closed[0])
    assert not closed.is_open and closed.closed_at is not None
    assert any(a["kind"] == "job_closed" for a in store.list_where(AUDIT, "subject_id", closed.job_id))
    adapter.postings.append(sre)
    r = svc.run_company("acme")
    assert r.counts[Outcome.REOPENED] == 1 and svc.get_job(closed.job_id).is_open


def test_fetch_error_never_closes(env):
    svc, adapter, _, _ = env
    svc.run_company("acme")
    adapter.error = FetchError(AdapterStatus.RETRYABLE_READ_ERROR, "503")
    for _ in range(3):
        assert svc.run_company("acme").status is RunStatus.FAILED
    assert all(j.is_open and set(j.feed_misses.values()) == {0} for j in svc.jobs("acme"))


def test_sudden_empty_feed_is_suspicious(env):
    svc, adapter, _, _ = env
    adapter.postings.append(posting(4, title="Data Engineer"))
    svc.run_company("acme")
    adapter.postings = []
    for _ in range(3):
        assert svc.run_company("acme").status is RunStatus.SUSPICIOUS
    assert len(svc.jobs("acme")) == 3


def test_halved_feed_is_suspicious(env):
    svc, adapter, _, _ = env
    adapter.postings = [posting(i, title=f"Role {i}") for i in range(20)]
    svc.run_company("acme")
    adapter.postings = adapter.postings[:5]
    assert svc.run_company("acme").status is RunStatus.SUSPICIOUS


def test_repost_detected(env):
    svc, adapter, _, _ = env
    svc.run_company("acme")
    adapter.postings = [p for p in adapter.postings if p.posting_id != "3"]
    svc.run_company("acme")
    svc.run_company("acme")  # SRE closed
    adapter.postings.append(posting(99, title="SRE"))  # same content, new posting id
    r = svc.run_company("acme")
    assert r.counts[Outcome.REPOST] == 1
    new = next(j for j in svc.jobs("acme") if j.canonical_key == "gh-internal:99")
    assert new.repost_of is not None and "possible_repost" in new.needs_review


def test_identical_open_jobs_flagged_as_duplicates(env):
    """Live finding: one employer posted the same role twice under different job ids."""
    svc, adapter, _, _ = env
    adapter.postings.append(posting(50, title="SRE"))  # same content as posting 3, different job
    r = svc.run_company("acme")
    jobs = {j.canonical_key: j for j in svc.jobs("acme")}
    dup = [j for j in jobs.values() if j.duplicate_of]
    assert len(dup) == 1 and "possible_duplicate" in dup[0].needs_review
    assert r.counts[Outcome.NEW] == 3


def test_kill_switch_blocks_fetch(env):
    svc, adapter, store, _ = env
    SettingsService(store).pause(Actor.OWNER)
    r = svc.run_company("acme")
    assert r.status is RunStatus.POLICY_BLOCKED and adapter.calls == 0


def test_robots_disallowed_company_never_fetched(env):
    svc, adapter, _, _ = env
    r = svc.run_company("goldman-sachs")
    assert r.status is RunStatus.POLICY_BLOCKED and "ROBOTS_DISALLOWED" in r.detail and adapter.calls == 0
    assert [x.company_id for x in svc.run_all()] == ["acme"]


# ---------------- manual import ----------------


def test_import_known_ats_url_fetches_from_api_and_merges_with_feed(env):
    svc, _adapter, _, _ = env
    res = svc.import_url("https://job-boards.greenhouse.io/acmegh/jobs/3")
    assert res.status is ImportStatus.INGESTED
    svc.run_company("acme")
    job = svc.get_job(res.job_id)
    assert len(job.sources) == 1 and job.sources[0].source_key == "greenhouse:acmegh:3"


def test_import_restricted_portal_records_owner_metadata_without_fetching(env):
    svc, adapter, _, _ = env
    url = "https://higher.gs.com/roles/177429"
    res = svc.import_url(url, title="GBM - Associate - Software Engineering", location="Bengaluru")
    assert res.status is ImportStatus.MANUAL_JOB and adapter.calls == 0
    job = svc.get_job(res.job_id)
    assert job.official_url == url and job.feed_misses == {}
    assert "manual_metadata" in job.needs_review
    again = svc.import_url(url + "#top")
    assert again.job_id == res.job_id, "same URL imports idempotently"


def test_import_unknown_company_goes_to_pending_registry(env):
    svc, _, store, _ = env
    res = svc.import_url("https://careers.unknown-co.example/jobs/1")
    assert res.status is ImportStatus.PENDING_REGISTRY
    assert store.list_where(PENDING, "host", "careers.unknown-co.example")
    res = svc.import_url("https://job-boards.greenhouse.io/someoneelse/jobs/7")
    assert res.status is ImportStatus.PENDING_REGISTRY


def test_import_rejects_unsafe_and_respects_kill_switch(env):
    svc, adapter, store, _ = env
    assert svc.import_url("http://job-boards.greenhouse.io/acmegh/jobs/3").status is ImportStatus.FAILED
    SettingsService(store).pause(Actor.OWNER)
    res = svc.import_url("https://job-boards.greenhouse.io/acmegh/jobs/3")
    assert res.status is ImportStatus.FAILED and "kill_switch" in res.detail and adapter.calls == 0


def test_import_closed_posting_reports_not_found(env):
    svc, _, _, _ = env
    res = svc.import_url("https://job-boards.greenhouse.io/acmegh/jobs/424242")
    assert res.status is ImportStatus.FAILED and "not found" in res.detail


# ---------------- end-to-end through the real Greenhouse adapter + API ----------------


def test_api_end_to_end_with_greenhouse_fixture(tmp_path):
    registry = tmp_path / "registry.yaml"
    registry.write_text(
        "companies:\n"
        "  - {company_id: acme, name: Acme, official_domain: acme.example,"
        " allowed_destinations: [acme.example, job-boards.greenhouse.io], ats_vendor: GREENHOUSE,"
        " ats_tenant: acmegh, discovery_permission: DOCUMENTED_PUBLIC_API}\n"
    )
    app = create_app(
        Settings(registry_path=registry),
        adapters={"greenhouse": GreenhouseAdapter(fetcher_for(fixture_router))},
    )
    client = TestClient(app)
    run = client.post("/discovery/run/acme").json()
    assert run["status"] == "OK" and run["postings"] == 4 and run["counts"] == {"NEW": 3}
    jobs = client.get("/jobs").json()
    assert len(jobs) == 3
    injected = next(j for j in jobs if j["title"] == "Senior Platform Engineer")
    assert injected["official_url"] is None and "official_url_unverified" in injected["needs_review"]
    assert client.get(f"/jobs/{jobs[0]['job_id']}").status_code == 200
    assert client.get("/jobs/nope").status_code == 404
    imp = client.post("/jobs/import", json={"url": "https://acme.example/careers?gh_jid=1004"}).json()
    assert imp["status"] == "INGESTED"
    assert client.post("/jobs/import", json={"url": "http://x.example"}).status_code == 422
