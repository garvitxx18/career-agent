"""Application workflow service: state machine + persistence (ADR-0002, ADR-0005).

Every mutation is one transaction that writes, atomically:
  the new application state, an append-only audit event, the idempotency record
  (task_runs/{key}) and any outbox messages. Replaying the same idempotency key
  returns the original result without side effects (at-least-once delivery safe).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from career_agent.domain.enums import Actor, ApplicationState
from career_agent.domain.ids import application_id as make_application_id
from career_agent.domain.models import Application, AuditEvent, SystemSettings, utcnow
from career_agent.persistence.base import AlreadyExists, DocumentStore, NotFound, Transaction
from career_agent.workflows.state_machine import TransitionCheck, TransitionError, validate_transition

APPLICATIONS = "applications"
AUDIT = "audit_events"
TASK_RUNS = "task_runs"
OUTBOX = "outbox"
LOCKS = "locks"
SETTINGS = "system_settings"
SETTINGS_DOC = "global"

Clock = Callable[[], datetime]


@dataclass(frozen=True)
class CreateResult:
    application: Application
    created: bool


@dataclass(frozen=True)
class TransitionResult:
    application: Application
    replayed: bool


class LockHeld(Exception):
    pass


class ApplicationService:
    def __init__(self, store: DocumentStore, clock: Clock = utcnow) -> None:
        self._store = store
        self._now = clock

    # ---------- creation (uniqueness on candidate/company/requisition) ----------

    def create_application(self, candidate_id: str, company_id: str, requisition_id: str, job_id: str) -> CreateResult:
        app_id = make_application_id(candidate_id, company_id, requisition_id)

        def _tx(tx: Transaction) -> CreateResult:
            existing = tx.get(APPLICATIONS, app_id)
            if existing is not None:
                return CreateResult(Application.model_validate(existing), created=False)
            now = self._now()
            app = Application(
                application_id=app_id,
                candidate_id=candidate_id,
                company_id=company_id,
                requisition_id=requisition_id,
                job_id=job_id,
                created_at=now,
                updated_at=now,
            )
            tx.create(APPLICATIONS, app_id, app.to_doc())
            tx.create(AUDIT, _event_id(), _audit(now, Actor.SYSTEM, "application_created", app_id).to_doc())
            return CreateResult(app, created=True)

        try:
            return self._store.run_transaction(_tx)
        except AlreadyExists:
            # Lost a race with a concurrent creator: the winner's document is canonical.
            doc = self._store.get(APPLICATIONS, app_id)
            if doc is None:  # pragma: no cover - would indicate a store bug
                raise
            return CreateResult(Application.model_validate(doc), created=False)

    # ---------- transitions ----------

    def transition(
        self,
        application_id: str,
        to_state: ApplicationState,
        *,
        actor: Actor,
        idempotency_key: str,
        reason: str = "",
        evidence: dict[str, str] | None = None,
        outbox: list[dict[str, str]] | None = None,
    ) -> TransitionResult:
        evidence = evidence or {}

        def _tx(tx: Transaction) -> TransitionResult:
            prior = tx.get(TASK_RUNS, idempotency_key)
            doc = tx.get(APPLICATIONS, application_id)
            if prior is not None:
                if prior.get("application_id") != application_id or prior.get("to_state") != to_state:
                    raise TransitionError("idempotency key reused for a different operation")
                if doc is None:  # pragma: no cover
                    raise NotFound(application_id)
                return TransitionResult(Application.model_validate(doc), replayed=True)
            if doc is None:
                raise NotFound(application_id)

            app = Application.model_validate(doc)
            validate_transition(
                TransitionCheck(
                    from_state=app.state,
                    to_state=to_state,
                    actor=actor,
                    submission_attempted=app.submission_attempted,
                    has_evidence=bool(
                        evidence.get("receipt_id")
                        or evidence.get("confirmation_message_id")
                        or evidence.get("confirmation_page")  # confirmation page seen in the assisted window
                        or (actor is Actor.OWNER and evidence.get("owner_attested"))  # "I submitted it"
                    ),
                )
            )
            now = self._now()
            updated = app.model_copy(
                update={
                    "state": to_state,
                    "updated_at": now,
                    "version": app.version + 1,
                    "submission_attempted": app.submission_attempted or to_state is ApplicationState.SUBMITTING,
                    "external_receipt_id": evidence.get("receipt_id", app.external_receipt_id),
                }
            )
            tx.set(APPLICATIONS, application_id, updated.to_doc())
            event = _audit(now, actor, "state_transition", application_id, app.state, to_state, reason, evidence)
            tx.create(AUDIT, event.event_id, event.to_doc())
            tx.create(
                TASK_RUNS,
                idempotency_key,
                {"application_id": application_id, "to_state": str(to_state), "at": now.isoformat()},
            )
            for msg in outbox or []:
                tx.create(
                    OUTBOX,
                    _event_id(),
                    {**msg, "application_id": application_id, "created_at": now.isoformat(), "sent": False},
                )
            return TransitionResult(updated, replayed=False)

        return self._store.run_transaction(_tx)

    def get(self, application_id: str) -> Application | None:
        doc = self._store.get(APPLICATIONS, application_id)
        return Application.model_validate(doc) if doc else None

    # ---------- per-application lease lock ----------

    def acquire_lock(self, application_id: str, holder: str, ttl: timedelta) -> None:
        def _tx(tx: Transaction) -> None:
            now = self._now()
            cur = tx.get(LOCKS, application_id)
            if cur and cur["holder"] != holder and datetime.fromisoformat(cur["lease_expires_at"]) > now:
                raise LockHeld(f"held by {cur['holder']}")
            tx.set(LOCKS, application_id, {"holder": holder, "lease_expires_at": (now + ttl).isoformat()})

        self._store.run_transaction(_tx)

    def heartbeat(self, application_id: str, holder: str, ttl: timedelta) -> None:
        def _tx(tx: Transaction) -> None:
            cur = tx.get(LOCKS, application_id)
            if not cur or cur["holder"] != holder:
                raise LockHeld("lock lost")
            tx.set(LOCKS, application_id, {"holder": holder, "lease_expires_at": (self._now() + ttl).isoformat()})

        self._store.run_transaction(_tx)

    def release_lock(self, application_id: str, holder: str) -> None:
        def _tx(tx: Transaction) -> None:
            cur = tx.get(LOCKS, application_id)
            if cur and cur["holder"] == holder:
                tx.delete(LOCKS, application_id)

        self._store.run_transaction(_tx)


class SettingsService:
    """Global mode, limits and kill switch. Only the owner may change them."""

    def __init__(self, store: DocumentStore, clock: Clock = utcnow) -> None:
        self._store = store
        self._now = clock

    def get(self) -> SystemSettings:
        doc = self._store.get(SETTINGS, SETTINGS_DOC)
        return SystemSettings.model_validate(doc) if doc else SystemSettings()

    def update(self, actor: Actor, **changes: object) -> SystemSettings:
        if actor is not Actor.OWNER:
            raise PermissionError("only the owner may change system settings")

        def _tx(tx: Transaction) -> SystemSettings:
            doc = tx.get(SETTINGS, SETTINGS_DOC)
            current = SystemSettings.model_validate(doc) if doc else SystemSettings()
            now = self._now()
            updated = SystemSettings.model_validate(
                {**current.model_dump(), **changes, "updated_at": now, "updated_by": actor}
            )
            tx.set(SETTINGS, SETTINGS_DOC, updated.to_doc())
            ev = _audit(now, actor, "settings_changed", SETTINGS_DOC, reason=",".join(sorted(changes)))
            tx.create(AUDIT, ev.event_id, ev.to_doc())
            return updated

        return self._store.run_transaction(_tx)

    def pause(self, actor: Actor) -> SystemSettings:
        return self.update(actor, paused=True)

    def resume(self, actor: Actor) -> SystemSettings:
        return self.update(actor, paused=False)


def _event_id() -> str:
    return "evt_" + uuid.uuid4().hex


def _audit(
    at: datetime,
    actor: Actor,
    kind: str,
    subject_id: str,
    from_state: ApplicationState | None = None,
    to_state: ApplicationState | None = None,
    reason: str = "",
    evidence: dict[str, str] | None = None,
) -> AuditEvent:
    return AuditEvent(
        event_id=_event_id(),
        at=at,
        actor=actor,
        kind=kind,
        subject_id=subject_id,
        from_state=from_state,
        to_state=to_state,
        reason=reason,
        evidence=evidence or {},
    )
