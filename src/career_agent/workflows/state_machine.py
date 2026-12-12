"""Canonical application state machine (charter §9, ADR-0004/0005).

Pure and deterministic: no I/O, no model calls. Persistence wraps this in a
transaction (see workflows/service.py).

Invariants enforced here:
  * Only the OWNER may move APPROVAL_PENDING -> APPROVED or mark a manual apply.
  * MODEL is never allowed to perform any transition.
  * SUBMITTING can only end in SUBMISSION_CONFIRMED or SUBMISSION_UNKNOWN.
  * SUBMISSION_UNKNOWN is never retried: it may only be reconciled to CONFIRMED
    or escalated to HUMAN_ACTION_REQUIRED.
  * Once a submission was attempted, the application can never re-enter the
    pre-submission path (prevents duplicate sends).
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass

from career_agent.domain.enums import Actor
from career_agent.domain.enums import ApplicationState as S

PRE_SUBMISSION: frozenset[S] = frozenset(
    {
        S.DISCOVERED,
        S.VERIFIED,
        S.ELIGIBILITY_CHECKED,
        S.MATCHED,
        S.RESUME_READY,
        S.APPLICATION_PREPARED,
        S.VALIDATED,
        S.APPROVAL_PENDING,
        S.APPROVED,
    }
)

TERMINAL: frozenset[S] = frozenset({S.SKIPPED, S.EXPIRED, S.FAILED, S.REJECTED, S.WITHDRAWN})

# Recoverable exception states: owner/system fixes the cause and the application
# goes back to be re-prepared (only if no submission was attempted).
RECOVERABLE: frozenset[S] = frozenset({S.POLICY_BLOCKED, S.AUTH_REQUIRED, S.PORTAL_CHANGED, S.HUMAN_ACTION_REQUIRED})

_HAPPY_PATH: list[S] = [
    S.DISCOVERED,
    S.VERIFIED,
    S.ELIGIBILITY_CHECKED,
    S.MATCHED,
    S.RESUME_READY,
    S.APPLICATION_PREPARED,
    S.VALIDATED,
    S.APPROVAL_PENDING,
    S.APPROVED,
    S.SUBMITTING,
    S.SUBMISSION_CONFIRMED,
]

_EXCEPTIONS_FROM_PRE: frozenset[S] = frozenset(
    {
        S.SKIPPED,
        S.EXPIRED,
        S.POLICY_BLOCKED,
        S.AUTH_REQUIRED,
        S.HUMAN_ACTION_REQUIRED,
        S.PORTAL_CHANGED,
        S.FAILED,
    }
)

_POST_CONFIRMATION: dict[S, frozenset[S]] = {
    S.SUBMISSION_CONFIRMED: frozenset({S.UNDER_REVIEW, S.INTERVIEW, S.REJECTED, S.WITHDRAWN}),
    S.UNDER_REVIEW: frozenset({S.INTERVIEW, S.REJECTED, S.WITHDRAWN}),
    S.INTERVIEW: frozenset({S.REJECTED, S.WITHDRAWN}),
}

# Owner applied by hand from a prepared packet (ADR-0004 "prepared manual apply").
_MANUAL_APPLY_FROM: frozenset[S] = frozenset({S.APPLICATION_PREPARED, S.VALIDATED, S.APPROVAL_PENDING, S.APPROVED})


def _build() -> dict[S, frozenset[S]]:
    table: dict[S, set[S]] = {s: set() for s in S}
    for a, b in itertools.pairwise(_HAPPY_PATH):
        table[a].add(b)
    for s in PRE_SUBMISSION:
        table[s] |= _EXCEPTIONS_FROM_PRE
    for s in _MANUAL_APPLY_FROM:
        table[s].add(S.SUBMISSION_CONFIRMED)
    # SUBMITTING: only outcomes, never back.
    table[S.SUBMITTING] = {S.SUBMISSION_CONFIRMED, S.SUBMISSION_UNKNOWN}
    table[S.SUBMISSION_UNKNOWN] = {S.SUBMISSION_CONFIRMED, S.HUMAN_ACTION_REQUIRED}
    for s, targets in _POST_CONFIRMATION.items():
        table[s] |= targets
    for s in RECOVERABLE:
        table[s] |= {S.APPLICATION_PREPARED, S.SKIPPED, S.EXPIRED, S.FAILED, S.SUBMISSION_CONFIRMED}
    for s in TERMINAL:
        table[s] = set()
    return {k: frozenset(v) for k, v in table.items()}


TRANSITIONS: dict[S, frozenset[S]] = _build()

_OWNER_ONLY_TARGETS: frozenset[S] = frozenset({S.APPROVED, S.WITHDRAWN})


class TransitionError(Exception):
    """Raised for any disallowed transition. Callers must not catch-and-retry blindly."""


@dataclass(frozen=True)
class TransitionCheck:
    from_state: S
    to_state: S
    actor: Actor
    submission_attempted: bool
    has_evidence: bool


def validate_transition(check: TransitionCheck) -> None:
    f, t, actor = check.from_state, check.to_state, check.actor

    if actor is Actor.MODEL:
        raise TransitionError("model actors may not change application state")

    if t not in TRANSITIONS[f]:
        raise TransitionError(f"illegal transition {f} -> {t}")

    if t in _OWNER_ONLY_TARGETS and actor is not Actor.OWNER:
        raise TransitionError(f"{t} requires the owner")

    if t is S.SUBMISSION_CONFIRMED:
        if not check.has_evidence:
            raise TransitionError("SUBMISSION_CONFIRMED requires evidence (receipt id or confirmation email)")
        manual = f in _MANUAL_APPLY_FROM or f in RECOVERABLE
        if manual and actor is not Actor.OWNER:
            raise TransitionError("only the owner can mark a manual application as submitted")

    if t is S.SUBMITTING and f is not S.APPROVED:
        raise TransitionError("SUBMITTING is only reachable from APPROVED")

    if check.submission_attempted and t in PRE_SUBMISSION | {S.SUBMITTING}:
        raise TransitionError("a submission was already attempted; re-entering the submit path is forbidden")


def is_terminal(state: S) -> bool:
    return state in TERMINAL
