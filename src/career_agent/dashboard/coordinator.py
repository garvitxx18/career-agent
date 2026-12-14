"""Apply flow behind the dashboard's Apply button (ADR-0008, assisted mode).

  Apply -> policy check -> one application per (candidate, company, requisition) -> resume PDF ->
  assisted window -> outcome recorded.

Duplicate guard: an application that is already submitted is never reopened, and a window that closed without a
confirmation page must be answered ("I submitted it" / "I didn't") before it can be reopened.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from career_agent.browser.assisted import AssistedOutcome
from career_agent.domain.enums import Actor, ApplicationState, ExternalAction
from career_agent.domain.geo import countries_from_locations
from career_agent.domain.models import Company, Job, utcnow
from career_agent.persistence.base import DocumentStore, Transaction
from career_agent.policy.engine import PolicyContext, evaluate
from career_agent.workflows.service import ApplicationService, SettingsService

SESSIONS = "assisted_sessions"
CANDIDATE_ID = "owner"

_PREP_PATH = [
    ApplicationState.VERIFIED,
    ApplicationState.ELIGIBILITY_CHECKED,
    ApplicationState.MATCHED,
    ApplicationState.RESUME_READY,
    ApplicationState.APPLICATION_PREPARED,
]
_SUBMITTED = {
    ApplicationState.SUBMISSION_CONFIRMED,
    ApplicationState.UNDER_REVIEW,
    ApplicationState.INTERVIEW,
    ApplicationState.REJECTED,
}


class Session(Protocol):
    async def run(self) -> AssistedOutcome: ...


SessionFactory = Callable[[str, frozenset[str], Job, Company, Path, str], Session]
ResumePreparer = Callable[[Job, str], tuple[Path, str]]  # (job, application_id) -> (pdf path, sha256)


@dataclass(frozen=True)
class ApplyResult:
    ok: bool
    message: str
    application_id: str | None = None


def apply_target(job: Job, company: Company) -> tuple[str, frozenset[str]] | None:
    """The posting's own application page and the hosts the window may fill on."""
    url: str | None = None
    for src in job.sources:
        tenant = src.source_key.split(":")[1] if src.source_key.count(":") >= 2 else None
        if src.kind == "greenhouse_api" and tenant:
            url = f"https://job-boards.greenhouse.io/{tenant}/jobs/{src.posting_id}"
        elif src.kind == "lever_api" and tenant:
            url = f"https://jobs.lever.co/{tenant}/{src.posting_id}/apply"
        elif src.kind == "ashby_api" and tenant:
            url = f"https://jobs.ashbyhq.com/{tenant}/{src.posting_id}/application"
        if url:
            break
    if url is None and job.official_url:  # manual import: only kept when the host is in the registry
        url = job.official_url
    if url is None:
        return None
    host = (urlsplit(url).hostname or "").lower()
    allowed = frozenset({host, *(d.lower() for d in company.allowed_destinations)})
    return url, allowed


class ApplyCoordinator:
    def __init__(
        self,
        store: DocumentStore,
        apps: ApplicationService,
        settings: SettingsService,
        jobs: Callable[[str], Job | None],
        companies: dict[str, Company],
        prepare_resume: ResumePreparer,
        session_factory: SessionFactory,
        background: bool = True,
    ) -> None:
        self._store = store
        self._apps = apps
        self._settings = settings
        self._jobs = jobs
        self._companies = companies
        self._prepare = prepare_resume
        self._factory = session_factory
        self._background = background
        self._busy = threading.Lock()  # one browser window at a time (charter: browser concurrency 1)

    # ------------------------------------------------------------------ apply

    def apply(self, job_id: str) -> ApplyResult:
        job = self._jobs(job_id)
        if job is None:
            return ApplyResult(False, "Job not found.")
        company = self._companies.get(job.company_id)
        if company is None:
            return ApplyResult(False, "Company not in the registry.")
        target = apply_target(job, company)
        if target is None:
            return ApplyResult(False, "No application page known for this job (add its site to the registry).")
        url, allowed = target
        decision = evaluate(
            PolicyContext(
                ExternalAction.ASSISTED_FILL,
                self._settings.get(),
                utcnow(),
                company=company,
                destination_host=urlsplit(url).hostname,
            )
        )
        if not decision.allowed:
            return ApplyResult(False, "Not allowed right now: " + ", ".join(decision.reasons))

        requisition = job.requisition_id or job.canonical_key
        app = self._apps.create_application(CANDIDATE_ID, company.company_id, requisition, job.job_id).application
        if app.state in _SUBMITTED:
            return ApplyResult(False, "You already applied to this job.", app.application_id)
        session = self._store.get(SESSIONS, app.application_id) or {}
        if session.get("status") == "RUNNING":
            return ApplyResult(False, "The window for this application is already open.", app.application_id)
        if session.get("needs_owner_answer"):
            return ApplyResult(
                False,
                "Last time the window closed without a confirmation page. "
                "Tell me whether you submitted it before reopening.",
                app.application_id,
            )
        if not self._busy.acquire(blocking=False):
            return ApplyResult(False, "Another application window is open. Finish that one first.")
        try:
            self._advance_to_prepared(app.application_id, app.state)
            pdf, sha = self._prepare(job, app.application_id)
        except Exception:
            self._busy.release()
            raise
        self._save_session(
            app.application_id,
            {"status": "RUNNING", "started_at": utcnow().isoformat(), "url": url, "needs_owner_answer": False},
        )
        sess = self._factory(url, allowed, job, company, pdf, sha)
        if self._background:
            threading.Thread(target=self._run, args=(app.application_id, sess), daemon=True).start()
        else:
            self._run(app.application_id, sess)
        return ApplyResult(True, "The application window is opening.", app.application_id)

    def _run(self, application_id: str, sess: Session) -> None:
        try:
            outcome = asyncio.run(sess.run())
        except Exception as exc:  # browser crashed or could not start
            outcome = AssistedOutcome("FAILED_TO_OPEN", fill_problems=[type(exc).__name__])
        finally:
            self._busy.release()
        self.record(application_id, outcome)

    def _advance_to_prepared(self, application_id: str, state: ApplicationState) -> None:
        if state is ApplicationState.DISCOVERED or state in _PREP_PATH[:-1]:
            start = 0 if state is ApplicationState.DISCOVERED else _PREP_PATH.index(state) + 1
            for target in _PREP_PATH[start:]:
                self._apps.transition(
                    application_id,
                    target,
                    actor=Actor.SYSTEM,
                    idempotency_key=f"{application_id}:prep:{target}",
                    reason="assisted_apply",
                )

    # ---------------------------------------------------------------- outcome

    def record(self, application_id: str, outcome: AssistedOutcome) -> None:
        doc: dict[str, Any] = {
            "status": outcome.status,
            "ended_at": utcnow().isoformat(),
            "filled": outcome.filled,
            "pages_seen": outcome.pages_seen,
            "left_for_owner": outcome.left_for_owner[:30],
            "problems": outcome.fill_problems[:30],
            "drafted": outcome.drafted[:30],
            "needs_owner_answer": outcome.status in ("CLOSED_UNCONFIRMED", "TIMED_OUT")
            or (outcome.status == "STOPPED" and outcome.pages_seen > 0),
        }
        if outcome.status == "CONFIRMED":
            self._apps.transition(
                application_id,
                ApplicationState.SUBMISSION_CONFIRMED,
                actor=Actor.OWNER,
                idempotency_key=f"{application_id}:confirmed",
                reason="confirmation_page",
                evidence=outcome.evidence,
            )
            doc["evidence"] = outcome.evidence
        self._save_session(application_id, doc)

    def owner_answer(self, application_id: str, submitted: bool) -> ApplyResult:
        session = self._store.get(SESSIONS, application_id) or {}
        if submitted:
            app = self._apps.get(application_id)
            if app is not None and app.state not in _SUBMITTED:
                self._apps.transition(
                    application_id,
                    ApplicationState.SUBMISSION_CONFIRMED,
                    actor=Actor.OWNER,
                    idempotency_key=f"{application_id}:confirmed",
                    reason="owner_says_submitted",
                    evidence={"owner_attested": utcnow().isoformat()},
                )
        self._save_session(
            application_id,
            {**session, "needs_owner_answer": False, "owner_answer": "submitted" if submitted else "not_submitted"},
        )
        return ApplyResult(True, "Recorded.", application_id)

    def session(self, application_id: str) -> dict[str, Any] | None:
        return self._store.get(SESSIONS, application_id)

    def _save_session(self, application_id: str, fields: dict[str, Any]) -> None:
        def _tx(tx: Transaction) -> None:
            old = tx.get(SESSIONS, application_id) or {}
            tx.set(SESSIONS, application_id, {**old, **fields, "application_id": application_id})

        self._store.run_transaction(_tx)


def job_countries(job: Job) -> str | None:
    return ",".join(sorted(countries_from_locations(job.locations))) or None
