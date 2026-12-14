"""Store contract + workflow service tests.

Parametrized over backends: `memory` always runs; `firestore` runs only when
FIRESTORE_EMULATOR_HOST is set (CI and the owner's Mac). Never a real project.
"""

import os
import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from career_agent.domain.enums import Actor
from career_agent.domain.enums import ApplicationState as S
from career_agent.persistence.base import AlreadyExists, NotFound, ReadAfterWrite, TransactionContention
from career_agent.persistence.memory import InMemoryStore
from career_agent.workflows.service import (
    AUDIT,
    OUTBOX,
    ApplicationService,
    LockHeld,
    SettingsService,
)
from career_agent.workflows.state_machine import TransitionError


def _firestore_store():
    if not os.environ.get("FIRESTORE_EMULATOR_HOST"):
        pytest.skip("FIRESTORE_EMULATOR_HOST not set")
    from google.cloud import firestore

    from career_agent.persistence.firestore import FirestoreStore

    # Unique project per test run isolates data inside the emulator.
    return FirestoreStore(firestore.Client(project=f"demo-test-{uuid.uuid4().hex[:8]}"))


@pytest.fixture(params=["memory", "sqlite", pytest.param("firestore", marks=pytest.mark.firestore)])
def store(request):
    if request.param == "sqlite":
        from career_agent.persistence.sqlite import SqliteStore

        return SqliteStore(request.getfixturevalue("tmp_path") / "state.db")
    return InMemoryStore() if request.param == "memory" else _firestore_store()


class FakeClock:
    def __init__(self):
        self.t = datetime(2026, 12, 13, 6, 0, tzinfo=UTC)

    def __call__(self):
        return self.t


# ---------------- store contract ----------------


def test_create_fails_if_exists(store):
    store.run_transaction(lambda tx: tx.create("c", "d", {"v": 1}))
    with pytest.raises(AlreadyExists):
        store.run_transaction(lambda tx: tx.create("c", "d", {"v": 2}))
    assert store.get("c", "d") == {"v": 1}


def test_transaction_is_atomic(store):
    def boom(tx):
        tx.set("c", "a", {"v": 1})
        raise RuntimeError("fail mid-transaction")

    with pytest.raises(RuntimeError):
        store.run_transaction(boom)
    assert store.get("c", "a") is None


def test_read_after_write_rejected(store):
    def bad(tx):
        tx.set("c", "a", {"v": 1})
        tx.get("c", "a")

    with pytest.raises(ReadAfterWrite):
        store.run_transaction(bad)


def test_list_where(store):
    store.run_transaction(lambda tx: tx.set("c", "a", {"k": "x"}))
    store.run_transaction(lambda tx: tx.set("c", "b", {"k": "y"}))
    assert [d["k"] for d in store.list_where("c", "k", "x")] == ["x"]


# ---------------- application service ----------------


def _advance(svc, app_id, states, actor_for=None):
    for s in states:
        actor = Actor.OWNER if s in (S.APPROVED, S.WITHDRAWN) else Actor.SYSTEM
        ev = {"receipt_id": "R-1"} if s is S.SUBMISSION_CONFIRMED else None
        svc.transition(app_id, s, actor=actor, idempotency_key=f"{app_id}:{s}", evidence=ev)


TO_APPROVED = [
    S.VERIFIED,
    S.ELIGIBILITY_CHECKED,
    S.MATCHED,
    S.RESUME_READY,
    S.APPLICATION_PREPARED,
    S.VALIDATED,
    S.APPROVAL_PENDING,
    S.APPROVED,
]


def test_create_is_idempotent(store):
    svc = ApplicationService(store)
    a = svc.create_application("me", "stripe", "REQ-1", "job_1")
    b = svc.create_application("me", "stripe", " req-1 ", "job_1")  # normalized requisition
    assert a.created and not b.created
    assert a.application.application_id == b.application.application_id


def test_concurrent_creates_produce_exactly_one(store):
    """Invariant: exactly one application document and exactly one creation audit record.

    Under lock-based contention (Firestore) a caller may get TransactionContention and
    can't know who won, so the strong check is on persisted state, not on return flags.
    """
    memory = isinstance(store, InMemoryStore)
    if memory:
        store = InMemoryStore(max_attempts=50, commit_delay=0.02)
    svc = ApplicationService(store)
    results, failures, barrier = [], [], threading.Barrier(16)

    def worker():
        barrier.wait()
        try:
            results.append(svc.create_application("me", "stripe", "REQ-9", "job_9"))
        except TransactionContention as e:
            failures.append(e)

    threads = [threading.Thread(target=worker) for _ in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results, "at least one caller must succeed"
    app_ids = {r.application.application_id for r in results}
    assert len(app_ids) == 1
    (app_id,) = app_ids
    creations = [a for a in store.list_where(AUDIT, "subject_id", app_id) if a["kind"] == "application_created"]
    assert len(creations) == 1, "exactly one creation must be persisted"
    assert sum(r.created for r in results) <= 1
    if memory:  # optimistic store with generous retries: everyone succeeds, one creator
        assert not failures and sum(r.created for r in results) == 1


def test_transition_writes_audit_and_outbox_atomically(store):
    svc = ApplicationService(store)
    app = svc.create_application("me", "stripe", "R2", "job_2").application
    svc.transition(
        app.application_id,
        S.VERIFIED,
        actor=Actor.SYSTEM,
        idempotency_key="k1",
        outbox=[{"topic": "workflow", "step": "eligibility"}],
    )
    audits = store.list_where(AUDIT, "subject_id", app.application_id)
    assert {a["kind"] for a in audits} == {"application_created", "state_transition"}
    assert len(store.list_where(OUTBOX, "application_id", app.application_id)) == 1


def test_replayed_task_has_no_side_effects(store):
    svc = ApplicationService(store)
    app = svc.create_application("me", "stripe", "R3", "job_3").application
    first = svc.transition(app.application_id, S.VERIFIED, actor=Actor.SYSTEM, idempotency_key="k")
    again = svc.transition(app.application_id, S.VERIFIED, actor=Actor.SYSTEM, idempotency_key="k")
    assert not first.replayed and again.replayed
    assert again.application.version == 1
    assert len(store.list_where(AUDIT, "subject_id", app.application_id)) == 2


def test_idempotency_key_cannot_be_reused_for_other_operation(store):
    svc = ApplicationService(store)
    app = svc.create_application("me", "stripe", "R4", "job_4").application
    svc.transition(app.application_id, S.VERIFIED, actor=Actor.SYSTEM, idempotency_key="k")
    with pytest.raises(TransitionError, match="reused"):
        svc.transition(app.application_id, S.ELIGIBILITY_CHECKED, actor=Actor.SYSTEM, idempotency_key="k")


def test_failed_transition_leaves_no_trace(store):
    svc = ApplicationService(store)
    app = svc.create_application("me", "stripe", "R5", "job_5").application
    with pytest.raises(TransitionError):
        svc.transition(app.application_id, S.APPROVED, actor=Actor.OWNER, idempotency_key="bad")
    assert svc.get(app.application_id).state is S.DISCOVERED
    # key was not consumed, so a legitimate operation may still use it later
    svc.transition(app.application_id, S.VERIFIED, actor=Actor.SYSTEM, idempotency_key="bad")


def test_unknown_submission_cannot_be_resubmitted(store):
    svc = ApplicationService(store)
    app_id = svc.create_application("me", "stripe", "R6", "job_6").application.application_id
    _advance(svc, app_id, [*TO_APPROVED, S.SUBMITTING])
    assert svc.get(app_id).submission_attempted
    svc.transition(app_id, S.SUBMISSION_UNKNOWN, actor=Actor.SYSTEM, idempotency_key="u")
    svc.transition(app_id, S.HUMAN_ACTION_REQUIRED, actor=Actor.SYSTEM, idempotency_key="h")
    with pytest.raises(TransitionError):
        svc.transition(app_id, S.APPLICATION_PREPARED, actor=Actor.OWNER, idempotency_key="p")
    # Owner reconciles with evidence from the confirmation email
    done = svc.transition(
        app_id,
        S.SUBMISSION_CONFIRMED,
        actor=Actor.OWNER,
        idempotency_key="c",
        evidence={"confirmation_message_id": "msg-1"},
    )
    assert done.application.state is S.SUBMISSION_CONFIRMED


def test_concurrent_submit_only_one_wins(store):
    if isinstance(store, InMemoryStore):
        store = InMemoryStore(max_attempts=50, commit_delay=0.02)
    svc = ApplicationService(store)
    app_id = svc.create_application("me", "stripe", "R7", "job_7").application.application_id
    _advance(svc, app_id, TO_APPROVED)
    ok, errors, barrier = [], [], threading.Barrier(8)

    def worker(i):
        barrier.wait()
        try:
            svc.transition(app_id, S.SUBMITTING, actor=Actor.SYSTEM, idempotency_key=f"submit-{i}")
            ok.append(i)
        except (TransitionError, TransactionContention) as e:
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(ok) == 1 and len(errors) == 7
    assert svc.get(app_id).state is S.SUBMITTING


def test_transition_unknown_application(store):
    with pytest.raises(NotFound):
        ApplicationService(store).transition("nope", S.VERIFIED, actor=Actor.SYSTEM, idempotency_key="x")


def test_lease_lock(store):
    clock = FakeClock()
    svc = ApplicationService(store, clock=clock)
    svc.acquire_lock("app", "w1", timedelta(seconds=30))
    with pytest.raises(LockHeld):
        svc.acquire_lock("app", "w2", timedelta(seconds=30))
    svc.acquire_lock("app", "w1", timedelta(seconds=30))  # re-entrant for holder
    clock.t += timedelta(seconds=31)
    svc.acquire_lock("app", "w2", timedelta(seconds=30))  # expired lease reclaimable
    with pytest.raises(LockHeld):
        svc.heartbeat("app", "w1", timedelta(seconds=30))
    svc.release_lock("app", "w2")
    svc.acquire_lock("app", "w3", timedelta(seconds=30))


def test_settings_owner_only_and_kill_switch(store):
    svc = SettingsService(store)
    assert svc.get().paused is False
    with pytest.raises(PermissionError):
        svc.pause(Actor.SYSTEM)
    with pytest.raises(PermissionError):
        svc.update(Actor.MODEL, max_applications_per_day=100)
    assert svc.pause(Actor.OWNER).paused is True
    assert svc.get().paused is True
    assert svc.resume(Actor.OWNER).paused is False
