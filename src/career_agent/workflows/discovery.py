"""Discovery and canonicalization (charter §5, M02).

run_company(): policy check -> fetch feed -> group postings -> upsert canonical jobs
-> closed-job detection (only after a successful, non-suspicious run).
import_url(): manual import (Tier C) without fetching arbitrary URLs.

Rules:
  * Canonical key = employer requisition id when the feed provides a real one,
    else the ATS job-group id. Many postings/sources map to one canonical job.
  * A job closes only after MISSES_TO_CLOSE consecutive successful runs without it.
    Fetch errors and suspicious runs (sudden empty/halved feed) never close jobs.
  * A job seen again after closing is reopened; description changes bump revision.
  * A new job whose fingerprint matches a closed job is flagged as a repost.
"""

from __future__ import annotations

import hashlib
import uuid
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from career_agent.adapters.discovery.base import DiscoveryAdapter, Posting, Workplace
from career_agent.adapters.discovery.http import FetchError, UrlRejected
from career_agent.adapters.discovery.manual import parse_job_url
from career_agent.domain.enums import Actor, AdapterStatus, DiscoveryPermission, ExternalAction
from career_agent.domain.ids import canonical_job_id, content_hash, provisional_job_fingerprint
from career_agent.domain.models import AuditEvent, Company, Job, SourceRecord, utcnow
from career_agent.persistence.base import DocumentStore, Transaction
from career_agent.policy.engine import PolicyContext, evaluate
from career_agent.workflows.service import SettingsService

JOBS = "jobs"
RUNS = "discovery_runs"
PENDING = "pending_companies"
AUDIT = "audit_events"

MISSES_TO_CLOSE = 2
SUSPICIOUS_MIN_PREVIOUS = 3
SUSPICIOUS_DROP_RATIO = 0.5
SUSPICIOUS_DROP_MIN_PREVIOUS = 10

_VENDOR_TO_ATS = {"GREENHOUSE": "greenhouse", "GREENHOUSE_EU": "greenhouse", "LEVER": "lever", "ASHBY": "ashby"}


class RunStatus(StrEnum):
    OK = "OK"
    SUSPICIOUS = "SUSPICIOUS"  # ingested, but closures skipped
    FAILED = "FAILED"
    POLICY_BLOCKED = "POLICY_BLOCKED"
    UNSUPPORTED = "UNSUPPORTED"


class Outcome(StrEnum):
    NEW = "NEW"
    REPOST = "REPOST"
    CHANGED = "CHANGED"
    UNCHANGED = "UNCHANGED"
    REOPENED = "REOPENED"


@dataclass
class RunReport:
    company_id: str
    status: RunStatus
    feed_key: str | None = None
    detail: str = ""
    postings: int = 0
    counts: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    closed: list[str] = field(default_factory=list)


class ImportStatus(StrEnum):
    INGESTED = "INGESTED"  # fetched from the documented listing API
    MANUAL_JOB = "MANUAL_JOB"  # recorded from owner-supplied metadata, no fetch
    PENDING_REGISTRY = "PENDING_REGISTRY"  # company/tenant not in registry yet
    FAILED = "FAILED"


@dataclass
class ImportResult:
    status: ImportStatus
    job_id: str | None = None
    detail: str = ""


class DiscoveryService:
    def __init__(
        self,
        store: DocumentStore,
        companies: list[Company],
        adapters: dict[str, DiscoveryAdapter],
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._store = store
        self._companies = {c.company_id: c for c in companies}
        self._adapters = adapters
        self._now = clock
        self._settings = SettingsService(store, clock)

    # ------------------------------------------------------------------ feeds

    def run_company(self, company_id: str) -> RunReport:
        company = self._companies.get(company_id)
        if company is None:
            return RunReport(company_id, RunStatus.UNSUPPORTED, detail="unknown company")
        now = self._now()
        decision = evaluate(PolicyContext(ExternalAction.DISCOVERY_FETCH, self._settings.get(), now, company=company))
        if not decision.allowed:
            return self._finish(RunReport(company_id, RunStatus.POLICY_BLOCKED, detail=",".join(decision.reasons)))

        ats = _VENDOR_TO_ATS.get(company.ats_vendor)
        adapter = self._adapters.get(ats or "")
        if adapter is None or not company.ats_tenant:
            return self._finish(
                RunReport(company_id, RunStatus.UNSUPPORTED, detail=f"no adapter for {company.ats_vendor}")
            )
        feed_key = f"{ats}:{company.ats_tenant}"

        try:
            postings = adapter.list_postings(company)
        except FetchError as e:
            # Never infer closure from an error (charter §5).
            return self._finish(RunReport(company_id, RunStatus.FAILED, feed_key, detail=str(e)))

        report = RunReport(company_id, RunStatus.OK, feed_key, postings=len(postings))
        groups: dict[str, list[Posting]] = defaultdict(list)
        for p in postings:
            groups[p.group_key].append(p)

        previously_open = [j for j in self._jobs_for_company(company_id) if j.is_open and feed_key in j.feed_misses]
        seen_ids: set[str] = set()
        for group in groups.values():
            job_id, outcome = self._ingest_group(company, group, feed_key, f"{ats}_api", now)
            seen_ids.add(job_id)
            report.counts[outcome] += 1

        prev = len(previously_open)
        if (not groups and prev >= SUSPICIOUS_MIN_PREVIOUS) or (
            prev >= SUSPICIOUS_DROP_MIN_PREVIOUS and len(groups) < prev * SUSPICIOUS_DROP_RATIO
        ):
            report.status = RunStatus.SUSPICIOUS
            report.detail = f"feed returned {len(groups)} jobs vs {prev} previously open; closures skipped"
            return self._finish(report)

        for job in previously_open:
            if job.job_id not in seen_ids and self._record_miss(job.job_id, feed_key, now):
                report.closed.append(job.job_id)
        return self._finish(report)

    def run_all(self) -> list[RunReport]:
        return [
            self.run_company(c.company_id)
            for c in self._companies.values()
            if c.discovery_permission is DiscoveryPermission.DOCUMENTED_PUBLIC_API
        ]

    # ---------------------------------------------------------------- ingest

    def _ingest_group(
        self, company: Company, group: list[Posting], feed_key: str | None, kind: str, now: datetime
    ) -> tuple[str, Outcome]:
        group = sorted(group, key=lambda p: p.posting_id)
        lead = group[0]
        job_id = canonical_job_id(company.company_id, lead.group_key)
        locations = sorted({loc for p in group for loc in p.locations})
        workplaces = {p.workplace for p in group}
        workplace = next(
            (w for w in (Workplace.REMOTE, Workplace.HYBRID, Workplace.ONSITE) if w in workplaces), Workplace.UNKNOWN
        )
        official_url = next((p.official_url for p in group if p.official_url), None)
        apply_url = next((p.apply_url for p in group if p.apply_url), None)
        chash = content_hash(f"{lead.title}\n{lead.description_text}\n{';'.join(locations)}")
        fingerprint = provisional_job_fingerprint(
            company.company_id, lead.title, locations[0] if locations else "", lead.description_text
        )
        new_sources = [
            SourceRecord(
                source_key=f"{p.ats}:{p.tenant}:{p.posting_id}",
                feed_key=feed_key,
                kind=kind,
                posting_id=p.posting_id,
                source_url=p.source_url,
                posting_url=p.official_url,
                first_seen_at=now,
                last_seen_at=now,
            )
            for p in group
        ]
        repost_of, duplicate_of = self._find_same_content(company.company_id, fingerprint, job_id)

        def _tx(tx: Transaction) -> Outcome:
            doc = tx.get(JOBS, job_id)
            if doc is None:
                review = []
                if not lead.requisition_id:
                    review.append("no_employer_requisition_id")
                if official_url is None:
                    review.append("official_url_unverified")
                job = Job(
                    job_id=job_id,
                    company_id=company.company_id,
                    canonical_key=lead.group_key,
                    requisition_id=lead.requisition_id,
                    requisition_verified=lead.requisition_id is not None,
                    title=lead.title,
                    locations=locations,
                    workplace=str(workplace),
                    employment_type=lead.employment_type,
                    department=lead.department,
                    official_url=official_url,
                    apply_url=apply_url,
                    description_text=lead.description_text,
                    content_hash=chash,
                    fingerprint=fingerprint,
                    employer_posted_at=min((p.posted_at for p in group if p.posted_at), default=None),
                    first_seen_at=now,
                    last_seen_at=now,
                    last_verified_at=now,
                    feed_misses={feed_key: 0} if feed_key else {},
                    repost_of=repost_of,
                    duplicate_of=duplicate_of,
                    sources=new_sources,
                    needs_review=review
                    + (["possible_repost"] if repost_of else [])
                    + (["possible_duplicate"] if duplicate_of else []),
                )
                tx.create(JOBS, job_id, job.to_doc())
                _audit(tx, now, "job_discovered", job_id, f"{feed_key or kind}")
                return Outcome.REPOST if repost_of else Outcome.NEW

            job = Job.model_validate(doc)
            outcome = Outcome.UNCHANGED
            update: dict[str, object] = {
                "last_seen_at": now,
                "last_verified_at": now,
                "sources": _merge_sources(job.sources, new_sources, now),
                "locations": sorted(set(job.locations) | set(locations)),
            }
            if feed_key:
                update["feed_misses"] = {**job.feed_misses, feed_key: 0}
            if not job.is_open:
                update.update(is_open=True, reopened_at=now, closed_at=None)
                outcome = Outcome.REOPENED
            if chash != job.content_hash:
                update.update(
                    title=lead.title,
                    description_text=lead.description_text,
                    content_hash=chash,
                    revision=job.revision + 1,
                    description_changed_at=now,
                    workplace=str(workplace),
                )
                if outcome is Outcome.UNCHANGED:
                    outcome = Outcome.CHANGED
            if official_url and not job.official_url:
                update["official_url"] = official_url
                update["needs_review"] = [r for r in job.needs_review if r != "official_url_unverified"]
            updated = job.model_copy(update=update)
            tx.set(JOBS, job_id, updated.to_doc())
            if outcome is not Outcome.UNCHANGED:
                _audit(tx, now, f"job_{outcome.lower()}", job_id, f"{feed_key or kind}")
            return outcome

        return job_id, self._store.run_transaction(_tx)

    def _record_miss(self, job_id: str, feed_key: str, now: datetime) -> bool:
        def _tx(tx: Transaction) -> bool:
            doc = tx.get(JOBS, job_id)
            if doc is None:
                return False
            job = Job.model_validate(doc)
            if not job.is_open:
                return False
            misses = {**job.feed_misses, feed_key: job.feed_misses.get(feed_key, 0) + 1}
            close = all(v >= MISSES_TO_CLOSE for v in misses.values())
            updated = job.model_copy(
                update={"feed_misses": misses, **({"is_open": False, "closed_at": now} if close else {})}
            )
            tx.set(JOBS, job_id, updated.to_doc())
            if close:
                _audit(tx, now, "job_closed", job_id, f"absent from {feed_key} for {MISSES_TO_CLOSE} runs")
            return close

        return self._store.run_transaction(_tx)

    def _find_same_content(self, company_id: str, fingerprint: str, job_id: str) -> tuple[str | None, str | None]:
        """(repost_of: a CLOSED job with same content, duplicate_of: an OPEN one)."""
        repost, dup = None, None
        for doc in self._store.list_where(JOBS, "fingerprint", fingerprint, limit=20):
            if doc.get("company_id") != company_id or doc.get("job_id") == job_id:
                continue
            if doc.get("is_open"):
                dup = dup or str(doc["job_id"])
            else:
                repost = repost or str(doc["job_id"])
        return repost, dup

    # ----------------------------------------------------------- manual import

    def import_url(self, url: str, *, title: str | None = None, location: str | None = None) -> ImportResult:
        companies = list(self._companies.values())
        try:
            ref = parse_job_url(url, companies)
        except UrlRejected as e:
            return ImportResult(ImportStatus.FAILED, detail=str(e))
        now = self._now()

        if ref.company is None:
            pending_id = hashlib.sha256(f"{ref.host}|{ref.ats}|{ref.tenant}".encode()).hexdigest()[:24]
            self._store.run_transaction(
                lambda tx: tx.set(
                    PENDING,
                    pending_id,
                    {
                        "host": ref.host,
                        "ats": ref.ats,
                        "tenant": ref.tenant,
                        "example_url": ref.url,
                        "at": now.isoformat(),
                    },
                )
            )
            return ImportResult(ImportStatus.PENDING_REGISTRY, detail=f"{ref.host} is not in the company registry")

        company = ref.company
        settings = self._settings.get()
        adapter = self._adapters.get(ref.ats or "")
        fetchable = (
            ref.ats is not None
            and ref.posting_id is not None
            and adapter is not None
            and company.discovery_permission is DiscoveryPermission.DOCUMENTED_PUBLIC_API
        )
        if fetchable and adapter is not None and ref.posting_id is not None:
            decision = evaluate(PolicyContext(ExternalAction.DISCOVERY_FETCH, settings, now, company=company))
            if not decision.allowed:
                return ImportResult(ImportStatus.FAILED, detail="blocked by policy: " + ",".join(decision.reasons))
            try:
                posting = adapter.get_posting(company, ref.posting_id)
            except FetchError as e:
                status = ImportStatus.FAILED
                if e.status is AdapterStatus.UNSUPPORTED:
                    return ImportResult(status, detail="posting not found on the official board (closed or moved?)")
                return ImportResult(status, detail=str(e))
            job_id, _ = self._ingest_group(company, [posting], f"{ref.ats}:{ref.tenant}", "manual_import", now)
            return ImportResult(ImportStatus.INGESTED, job_id)

        return self._manual_job(company, ref.url, ref.host, title, location, now)

    def _manual_job(
        self, company: Company, url: str, host: str, title: str | None, location: str | None, now: datetime
    ) -> ImportResult:
        """No automated fetch allowed/possible (e.g. robots-disallowed bank portals): record owner metadata."""
        on_registry_host = host in {h.lower() for h in company.allowed_destinations}
        key = "manual:" + hashlib.sha256(url.encode()).hexdigest()[:24]
        review = ["manual_metadata"]
        if not title:
            review.append("title_missing")
        if not on_registry_host:
            review.append("url_host_not_in_registry")
        posting = Posting(
            ats="manual",
            tenant="manual",
            posting_id=key.removeprefix("manual:"),
            group_key=key,
            requisition_id=None,
            title=(title or "(title pending)").strip()[:300],
            locations=[location.strip()] if location else [],
            workplace=Workplace.UNKNOWN,
            official_url=url if on_registry_host else None,
            description_text="",
            source_url=url,
        )
        job_id, _ = self._ingest_group(company, [posting], None, "manual_import", now)

        def _tx(tx: Transaction) -> None:
            doc = tx.get(JOBS, job_id)
            if doc is not None:
                merged = sorted(set(doc.get("needs_review", [])) | set(review))
                tx.set(JOBS, job_id, {**doc, "needs_review": merged})

        self._store.run_transaction(_tx)
        return ImportResult(ImportStatus.MANUAL_JOB, job_id)

    # ------------------------------------------------------------------ reads

    def _jobs_for_company(self, company_id: str) -> list[Job]:
        return [Job.model_validate(d) for d in self._store.list_where(JOBS, "company_id", company_id, limit=5000)]

    def jobs(self, company_id: str | None = None, open_only: bool = True) -> list[Job]:
        ids = [company_id] if company_id else list(self._companies)
        out = [j for cid in ids for j in self._jobs_for_company(cid) if j.is_open or not open_only]
        return sorted(out, key=lambda j: j.first_seen_at, reverse=True)

    def get_job(self, job_id: str) -> Job | None:
        doc = self._store.get(JOBS, job_id)
        return Job.model_validate(doc) if doc else None

    def _finish(self, report: RunReport) -> RunReport:
        now = self._now()
        run_id = "run_" + uuid.uuid4().hex
        doc = {
            "run_id": run_id,
            "company_id": report.company_id,
            "feed_key": report.feed_key,
            "status": str(report.status),
            "detail": report.detail,
            "postings": report.postings,
            "counts": dict(report.counts),
            "closed": report.closed,
            "at": now.isoformat(),
        }
        self._store.run_transaction(lambda tx: tx.create(RUNS, run_id, doc))
        return report


def _merge_sources(existing: list[SourceRecord], incoming: list[SourceRecord], now: datetime) -> list[SourceRecord]:
    by_key = {s.source_key: s for s in existing}
    for s in incoming:
        prior = by_key.get(s.source_key)
        by_key[s.source_key] = s.model_copy(update={"first_seen_at": prior.first_seen_at}) if prior else s
    return sorted(by_key.values(), key=lambda s: s.source_key)


def _audit(tx: Transaction, now: datetime, kind: str, subject: str, reason: str) -> None:
    ev = AuditEvent(
        event_id="evt_" + uuid.uuid4().hex, at=now, actor=Actor.SYSTEM, kind=kind, subject_id=subject, reason=reason
    )
    tx.create(AUDIT, ev.event_id, ev.to_doc())
