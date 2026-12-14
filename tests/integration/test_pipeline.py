"""Refresh pipeline on the local SQLite store with fake feeds and a fake matcher (no network, no model)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from career_agent.domain.profile import load_profile
from career_agent.matching.match import MATCHES, MatchResult, Tier
from career_agent.matching.prefilter import Gate
from career_agent.persistence.sqlite import SqliteStore
from career_agent.pipeline import JOB_SUMMARIES, refresh
from career_agent.workflows.discovery import DiscoveryService
from tests.discovery_helpers import company
from tests.integration.test_discovery_service import Clock, FakeAdapter, posting

ROOT = Path(__file__).resolve().parents[2]
PROFILE = load_profile(ROOT / "tests" / "fixtures" / "profile_example.yaml")


class FakeMatcher:
    def __init__(self, store: SqliteStore) -> None:
        self.store, self.calls = store, 0

    def cache_key(self, job: Any) -> str:
        return f"m_{job.job_id}_{job.content_hash}"

    def evaluate(self, job: Any, company: Any) -> MatchResult:
        if self.store.get(MATCHES, self.cache_key(job)) is None:
            self.calls += 1  # a real model call (cached ones are free)
        self.store.run_transaction(lambda tx: tx.set(MATCHES, self.cache_key(job), {"x": 1}))
        return MatchResult(job.job_id, 80.0, Tier.STANDARD, {}, (), (), Gate.PASS, "fake", "v", "d", 0.0, None)


def setup(tmp_path: Path, postings: list[Any]) -> tuple[SqliteStore, DiscoveryService, dict[str, Any], FakeAdapter]:
    store = SqliteStore(tmp_path / "state.db")
    acme = company("acme")
    adapter = FakeAdapter(postings)
    disc = DiscoveryService(store, [acme], {"greenhouse": adapter}, clock=Clock())
    return store, disc, {"acme": acme}, adapter


def test_refresh_saves_summaries_caps_model_calls_and_reuses_cache(tmp_path: Path) -> None:
    posts = [posting(i, title="Backend Engineer", desc=f"Java Spring Kafka role {i}") for i in range(1, 4)]
    posts.append(posting(9, title="Sales Manager", desc="quota"))
    store, disc, companies, _ = setup(tmp_path, posts)
    m = FakeMatcher(store)

    r1 = refresh(store, disc, companies, PROFILE, m, max_llm=2, today=date(2026, 12, 14))  # type: ignore[arg-type]
    assert r1.open_jobs == 4 and r1.matched == 2 and m.calls == 2
    docs = store.list_where(JOB_SUMMARIES, "company_id", "acme")
    assert len(docs) == 4
    assert sum(1 for d in docs if d["matched"]) == 2
    sales = next(d for d in docs if d["title"] == "Sales Manager")
    assert sales["gate"] == "SKIP" and not sales["matched"]

    r2 = refresh(store, disc, companies, PROFILE, m, max_llm=1, today=date(2026, 12, 14))  # type: ignore[arg-type]
    assert m.calls == 3  # the 2 cached matches cost nothing; budget 1 buys one new match
    assert r2.matched == 3
    assert sum(1 for d in store.list_where(JOB_SUMMARIES, "company_id", "acme") if d["matched"]) == 3


def test_closed_jobs_marked_closed(tmp_path: Path) -> None:
    posts = [posting(1, desc="Java Spring Kafka"), posting(2, desc="Java Kafka Go")]
    store, disc, companies, adapter = setup(tmp_path, posts)
    refresh(store, disc, companies, PROFILE, None, 0, date(2026, 12, 14))
    adapter.postings = [posts[0]]
    for _ in range(3):  # closure needs consecutive successful misses
        disc._now.tick() if hasattr(disc._now, "tick") else None  # type: ignore[attr-defined]
        refresh(store, disc, companies, PROFILE, None, 0, date(2026, 12, 14))
    docs = {d["title"] + d["job_id"][-4:]: d["is_open"] for d in store.list_where(JOB_SUMMARIES, "company_id", "acme")}
    assert sorted(docs.values()) == [False, True]
