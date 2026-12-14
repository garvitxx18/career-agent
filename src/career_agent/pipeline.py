"""Refresh: discovery -> prefilter -> (capped) Gemini match -> saved summaries for the dashboard.

Run from scripts/refresh.py on the owner's Mac. Model calls are capped per run and cached by job content +
profile, so re-running is free for jobs that did not change.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from career_agent.agents.llm import LLMError
from career_agent.domain.models import Company, Job, utcnow
from career_agent.domain.profile import CandidateProfile
from career_agent.matching.match import MATCHES, MatchResult, MatchService
from career_agent.matching.prefilter import Gate, PrefilterResult, prefilter, worth_matching
from career_agent.persistence.base import DocumentStore, Transaction
from career_agent.workflows.discovery import DiscoveryService

JOB_SUMMARIES = "job_summaries"  # one per job: what the inbox shows


@dataclass
class RefreshReport:
    companies: dict[str, str] = field(default_factory=dict)  # company_id -> run status
    open_jobs: int = 0
    gates: Counter[str] = field(default_factory=Counter)
    matched: int = 0
    match_errors: int = 0
    held_for_owner: int = 0
    tiers: Counter[str] = field(default_factory=Counter)


def summary_doc(job: Job, gate: PrefilterResult, match: MatchResult | None) -> dict[str, object]:
    return {
        "job_id": job.job_id,
        "company_id": job.company_id,
        "title": job.title,
        "locations": job.locations,
        "is_open": job.is_open,
        "gate": str(gate.gate),
        "gate_reasons": list(gate.reasons),
        "score": match.score if match else None,
        "tier": str(match.tier) if match else None,
        "match_reasons": list(match.reasons) if match else [],
        "match_flags": list(match.flags) if match else [],
        "matched": match is not None and match.score is not None,
        "duplicate_of": job.duplicate_of,
        "updated_at": utcnow().isoformat(),
    }


def refresh(
    store: DocumentStore,
    discovery: DiscoveryService,
    companies: dict[str, Company],
    profile: CandidateProfile,
    matcher: MatchService | None,
    max_llm: int,
    today: date,
    only: list[str] | None = None,
    progress: Callable[[str], None] = lambda _msg: None,
) -> RefreshReport:
    report = RefreshReport()
    targets = only or list(companies)
    for i, cid in enumerate(targets, 1):
        progress(f"[{i}/{len(targets)}] {cid} ...")
        r = discovery.run_company(cid)
        report.companies[cid] = str(r.status)
        progress(f"[{i}/{len(targets)}] {cid}: {r.status} postings={r.postings}")

    jobs = [j for j in discovery.jobs() if not only or j.company_id in only]
    report.open_jobs = len(jobs)
    progress(f"prefiltering {len(jobs)} open jobs and saving summaries ...")
    budget = max_llm
    # Matching order: PASS before REVIEW, newest first, so the cap spends on the likeliest fits.
    gated = [(j, prefilter(j, companies[j.company_id], profile, today)) for j in jobs]
    gated.sort(key=lambda x: (x[1].gate is not Gate.PASS, -(x[0].first_seen_at.timestamp())))
    for job, gate in gated:
        report.gates[str(gate.gate)] += 1
        existing = store.get(JOB_SUMMARIES, job.job_id)
        match: MatchResult | None = None
        wants_match = (
            matcher is not None
            and not job.duplicate_of
            and (gate.gate is Gate.PASS or (gate.gate is Gate.REVIEW and worth_matching(gate, profile)))
        )
        if gate.gate is Gate.REVIEW and not worth_matching(gate, profile):
            report.held_for_owner += 1
        if wants_match and matcher is not None:
            cached = store.get(MATCHES, matcher.cache_key(job)) is not None  # same content + profile: free
            if cached or budget > 0:
                try:
                    if not cached:
                        progress(f"scoring with Gemini: {job.title[:70]} ({job.company_id})")
                    match = matcher.evaluate(job, companies[job.company_id])
                    budget -= 0 if cached else 1
                    report.matched += 1
                    report.tiers[str(match.tier)] += 1
                except LLMError:
                    report.match_errors += 1
            elif existing and existing.get("matched"):
                continue  # still eligible; keep the earlier match summary (this run's budget is spent)
        save_summary(store, summary_doc(job, gate, match))

    # Jobs that closed since the last refresh: mark their summaries closed.
    open_ids = {j.job_id for j in jobs}
    for cid in only or list(companies):
        for doc in store.list_where(JOB_SUMMARIES, "company_id", cid, limit=5000):
            if doc.get("is_open") and doc["job_id"] not in open_ids:
                save_summary(store, {**doc, "is_open": False})
    return report


def save_summary(store: DocumentStore, doc: dict[str, object]) -> None:
    def _tx(tx: Transaction) -> None:
        tx.set(JOB_SUMMARIES, str(doc["job_id"]), doc)

    store.run_transaction(_tx)
