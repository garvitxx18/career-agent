import itertools

import pytest

from career_agent.domain.enums import Actor
from career_agent.domain.enums import ApplicationState as S
from career_agent.workflows.state_machine import (
    PRE_SUBMISSION,
    TERMINAL,
    TRANSITIONS,
    TransitionCheck,
    TransitionError,
    validate_transition,
)

HAPPY = [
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
    S.UNDER_REVIEW,
    S.INTERVIEW,
    S.REJECTED,
]


def check(f, t, actor=Actor.SYSTEM, attempted=False, evidence=False):
    validate_transition(TransitionCheck(f, t, actor, attempted, evidence))


def actor_for(target):
    return Actor.OWNER if target in (S.APPROVED, S.WITHDRAWN) else Actor.SYSTEM


def test_every_state_has_a_table_entry():
    assert set(TRANSITIONS) == set(S)


def test_happy_path_is_valid():
    attempted = False
    for f, t in itertools.pairwise(HAPPY):
        check(f, t, actor_for(t), attempted, evidence=(t is S.SUBMISSION_CONFIRMED))
        attempted = attempted or t is S.SUBMITTING


@pytest.mark.parametrize("state", sorted(TERMINAL))
def test_terminal_states_have_no_exits(state):
    assert TRANSITIONS[state] == frozenset()


@pytest.mark.parametrize("f,t", [(f, t) for f in S for t in TRANSITIONS[f]])
def test_model_actor_can_never_transition(f, t):
    with pytest.raises(TransitionError, match="model"):
        check(f, t, Actor.MODEL, evidence=True)


def test_only_approved_leads_to_submitting():
    sources = {f for f in S if S.SUBMITTING in TRANSITIONS[f]}
    assert sources == {S.APPROVED}


def test_approval_requires_owner():
    with pytest.raises(TransitionError, match="owner"):
        check(S.APPROVAL_PENDING, S.APPROVED, Actor.SYSTEM)
    check(S.APPROVAL_PENDING, S.APPROVED, Actor.OWNER)


def test_submitting_only_ends_in_confirmed_or_unknown():
    assert TRANSITIONS[S.SUBMITTING] == {S.SUBMISSION_CONFIRMED, S.SUBMISSION_UNKNOWN}


def test_submission_unknown_is_never_retried():
    assert S.SUBMITTING not in TRANSITIONS[S.SUBMISSION_UNKNOWN]
    assert not (TRANSITIONS[S.SUBMISSION_UNKNOWN] & PRE_SUBMISSION)
    with pytest.raises(TransitionError):
        check(S.SUBMISSION_UNKNOWN, S.SUBMITTING, attempted=True)


def test_after_attempt_cannot_reenter_pre_submission_via_recovery():
    # SUBMISSION_UNKNOWN -> HUMAN_ACTION_REQUIRED is allowed, but going back to
    # APPLICATION_PREPARED from there would enable a duplicate send.
    check(S.SUBMISSION_UNKNOWN, S.HUMAN_ACTION_REQUIRED, attempted=True)
    with pytest.raises(TransitionError, match="already attempted"):
        check(S.HUMAN_ACTION_REQUIRED, S.APPLICATION_PREPARED, Actor.OWNER, attempted=True)


def test_recovery_allowed_when_nothing_was_sent():
    check(S.AUTH_REQUIRED, S.APPLICATION_PREPARED, attempted=False)


def test_confirmation_requires_evidence():
    with pytest.raises(TransitionError, match="evidence"):
        check(S.SUBMITTING, S.SUBMISSION_CONFIRMED, attempted=True, evidence=False)
    check(S.SUBMITTING, S.SUBMISSION_CONFIRMED, attempted=True, evidence=True)


def test_manual_apply_owner_only_with_evidence():
    with pytest.raises(TransitionError, match="owner"):
        check(S.APPLICATION_PREPARED, S.SUBMISSION_CONFIRMED, Actor.SYSTEM, evidence=True)
    with pytest.raises(TransitionError, match="evidence"):
        check(S.APPLICATION_PREPARED, S.SUBMISSION_CONFIRMED, Actor.OWNER, evidence=False)
    check(S.APPLICATION_PREPARED, S.SUBMISSION_CONFIRMED, Actor.OWNER, evidence=True)


def test_cannot_skip_steps():
    with pytest.raises(TransitionError, match="illegal"):
        check(S.DISCOVERED, S.APPROVED, Actor.OWNER)
    with pytest.raises(TransitionError, match="illegal"):
        check(S.MATCHED, S.SUBMITTING)


def test_withdraw_is_owner_only():
    with pytest.raises(TransitionError):
        check(S.UNDER_REVIEW, S.WITHDRAWN, Actor.SYSTEM)
    check(S.UNDER_REVIEW, S.WITHDRAWN, Actor.OWNER)


def test_every_non_terminal_state_reachable_from_discovered():
    seen, frontier = {S.DISCOVERED}, [S.DISCOVERED]
    while frontier:
        s = frontier.pop()
        for t in TRANSITIONS[s]:
            if t not in seen:
                seen.add(t)
                frontier.append(t)
    assert seen == set(S)
