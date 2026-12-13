"""M04 mocked authentication matrix (charter §7 'Authentication feasibility proof').

Every case runs against fake portals and a fake mailbox. Nothing here touches a real site.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest

from career_agent.auth.broker import (
    ACCOUNTS,
    MAX_FAILURES,
    AuthBroker,
    AuthStatus,
    Outcome,
    PortalSpec,
    SessionContext,
    password_ref,
    session_ref,
)
from career_agent.auth.secrets import MemorySecretStore
from career_agent.auth.verification import VerificationBroker, VerificationStatus
from career_agent.email.gmail_reader import EmailMessage
from career_agent.persistence.memory import InMemoryStore

T0 = datetime(2026, 12, 13, 6, 0, tzinfo=UTC)
MAILBOX = "jobs.owner@example.com"


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


@dataclass
class FakePortal:
    """Scriptable portal. `existence` is what the sign-in page reveals: exists/absent/unknown."""

    existence: str = "absent"
    login_outcomes: list[Outcome] = field(default_factory=lambda: [Outcome.OK])
    register_outcome: Outcome = Outcome.OK
    verify_ok: str | None = None  # expected code; None = any
    valid_sessions: set[str] = field(default_factory=set)
    calls: list[str] = field(default_factory=list)
    seen_passwords: list[str] = field(default_factory=list)
    submitted_values: list[str] = field(default_factory=list)

    def restore_session(self, ctx: SessionContext, blob: str) -> bool:
        self.calls.append("restore")
        return blob in self.valid_sessions

    def account_status(self, ctx: SessionContext) -> str:
        return self.existence

    def login(self, ctx: SessionContext, username: str, password: str) -> Outcome:
        self.calls.append("login")
        self.seen_passwords.append(password)
        return self.login_outcomes.pop(0) if self.login_outcomes else Outcome.BAD_CREDENTIALS

    def register(self, ctx: SessionContext, username: str, password: str) -> Outcome:
        self.calls.append("register")
        self.seen_passwords.append(password)
        if self.register_outcome in (Outcome.OK, Outcome.VERIFICATION_REQUIRED):
            self.existence = "exists"
        return self.register_outcome

    def submit_verification(self, ctx: SessionContext, value: str) -> Outcome:
        self.calls.append("verify")
        self.submitted_values.append(value)
        return Outcome.OK if self.verify_ok in (None, value) else Outcome.UNEXPECTED

    def export_session(self, ctx: SessionContext) -> str:
        blob = f"session-for-{ctx.key}"
        self.valid_sessions.add(blob)
        return blob


SPEC = PortalSpec("greenhouse:acme", MAILBOX, ("greenhouse-mail.io",), ("acme.greenhouse.io",))


def mail(
    text: str,
    at: datetime,
    sender: str = "no-reply@us.greenhouse-mail.io",
    mid: str = "m1",
    subject: str = "Your verification code",
) -> EmailMessage:
    return EmailMessage(mid, "t", "Acme", sender, subject, at, text)


class Rig:
    def __init__(self, allowed: bool = True) -> None:
        self.clock = Clock()
        self.secrets = MemorySecretStore()
        self.store = InMemoryStore()
        self.verifier = VerificationBroker()
        self.inbox: list[EmailMessage] = []  # mail that "arrives" on the next poll
        self.broker = AuthBroker(
            self.secrets,
            self.store,
            self.verifier,
            lambda _p: allowed,
            self.poll,
            clock=self.clock,
            verification_polls=3,
        )

    def poll(self) -> None:
        self.clock.now += timedelta(seconds=20)
        for m in self.inbox:
            self.verifier.offer(m)
        self.inbox.clear()


CAND = "cand-1"


# ------------------------------------------------------------------- matrix


def test_policy_blocked_does_nothing() -> None:
    rig, portal = Rig(allowed=False), FakePortal()
    r = rig.broker.ensure_authenticated(SPEC, portal, CAND)
    assert r.status is AuthStatus.POLICY_BLOCKED and portal.calls == []


def test_existing_session_is_reused() -> None:
    rig, portal = Rig(), FakePortal(existence="exists")
    ctx = SessionContext(SPEC.portal_id, CAND)
    rig.secrets.put(session_ref(ctx), "s1")
    portal.valid_sessions.add("s1")
    r = rig.broker.ensure_authenticated(SPEC, portal, CAND)
    assert r.status is AuthStatus.AUTHENTICATED and r.reason == "session_restored" and portal.calls == ["restore"]


def test_expired_session_falls_back_to_login_and_refreshes_session() -> None:
    rig, portal = Rig(), FakePortal(existence="exists")
    ctx = SessionContext(SPEC.portal_id, CAND)
    rig.secrets.put(session_ref(ctx), "stale")
    rig.secrets.put(password_ref(ctx), "pw")
    r = rig.broker.ensure_authenticated(SPEC, portal, CAND)
    assert r.status is AuthStatus.AUTHENTICATED and portal.calls == ["restore", "login"]
    assert rig.secrets.get(session_ref(ctx)) == f"session-for-{ctx.key}"


def test_registration_requires_owner_approval() -> None:
    rig, portal = Rig(), FakePortal(existence="absent")
    r = rig.broker.ensure_authenticated(SPEC, portal, CAND)
    assert r.status is AuthStatus.HUMAN_ACTION_REQUIRED and r.reason == "registration_needs_owner_approval"
    assert "register" not in portal.calls


def test_unknown_account_existence_never_registers() -> None:
    rig, portal = Rig(), FakePortal(existence="unknown")
    spec = PortalSpec(**{**SPEC.__dict__, "registration_approved": True})
    r = rig.broker.ensure_authenticated(spec, portal, CAND)
    assert r.reason == "account_existence_unknown" and "register" not in portal.calls


def test_approved_registration_with_email_code() -> None:
    rig, portal = (
        Rig(),
        FakePortal(existence="absent", register_outcome=Outcome.VERIFICATION_REQUIRED, verify_ok="483920"),
    )
    spec = PortalSpec(**{**SPEC.__dict__, "registration_approved": True})
    rig.inbox.append(mail("Your verification code is 483920", T0 + timedelta(seconds=5)))
    r = rig.broker.ensure_authenticated(spec, portal, CAND)
    assert r.status is AuthStatus.AUTHENTICATED, r
    assert portal.calls == ["register", "verify"] and portal.submitted_values == ["483920"]
    ctx = SessionContext(spec.portal_id, CAND)
    pw = rig.secrets.get(password_ref(ctx))
    assert pw and len(pw) >= 24 and portal.seen_passwords == [pw]
    # result and account doc carry no secrets
    acct = rig.store.get(ACCOUNTS, ctx.key)
    assert acct is not None and acct["registered"] is True
    for blob in (repr(r), repr(acct)):
        assert pw not in blob and "483920" not in blob and "session-for" not in blob
    # second run: already registered, session restore; no second registration
    r2 = rig.broker.ensure_authenticated(spec, portal, CAND)
    assert r2.reason == "session_restored" and portal.calls.count("register") == 1


def test_stale_and_wrong_sender_verification_mail_is_ignored() -> None:
    rig, portal = Rig(), FakePortal(existence="absent", register_outcome=Outcome.VERIFICATION_REQUIRED)
    spec = PortalSpec(**{**SPEC.__dict__, "registration_approved": True})
    rig.inbox += [
        mail("Your code is 111111", T0 - timedelta(hours=2), mid="old"),  # before challenge
        mail("Your code is 222222", T0 + timedelta(seconds=5), sender="phish@evil.example", mid="evil"),
    ]
    r = rig.broker.ensure_authenticated(spec, portal, CAND)
    assert r.status is AuthStatus.HUMAN_ACTION_REQUIRED and r.reason == "verification_pending"
    assert portal.submitted_values == []


def test_two_different_codes_are_ambiguous_and_go_to_human() -> None:
    rig, portal = Rig(), FakePortal(existence="absent", register_outcome=Outcome.VERIFICATION_REQUIRED)
    spec = PortalSpec(**{**SPEC.__dict__, "registration_approved": True})
    rig.inbox += [
        mail("code 333333", T0 + timedelta(seconds=3), mid="a"),
        mail("code 444444", T0 + timedelta(seconds=9), mid="b"),
    ]
    r = rig.broker.ensure_authenticated(spec, portal, CAND)
    assert r.reason == "verification_ambiguous" and portal.submitted_values == []


def test_duplicate_delivery_of_same_code_is_fine() -> None:
    v = VerificationBroker()
    ch = v.open("p", MAILBOX, ("greenhouse-mail.io",), (), T0)
    m = mail("code 555555", T0 + timedelta(seconds=5))
    v.offer(m)
    v.offer(m)
    v.offer(mail("code 555555", T0 + timedelta(seconds=7), mid="m2"))
    assert v.status(ch.challenge_id, T0) is VerificationStatus.READY
    assert v.consume(ch.challenge_id) == "555555"
    with pytest.raises(KeyError):
        v.consume(ch.challenge_id)  # one-time


def test_verification_expires() -> None:
    v = VerificationBroker()
    ch = v.open("p", MAILBOX, ("greenhouse-mail.io",), (), T0, window=timedelta(minutes=10))
    v.offer(mail("code 666666", T0 + timedelta(minutes=11)))
    assert v.status(ch.challenge_id, T0 + timedelta(minutes=11)) is VerificationStatus.EXPIRED


def test_verification_link_must_match_portal_host() -> None:
    v = VerificationBroker()
    good = v.open("p", MAILBOX, ("greenhouse-mail.io",), ("acme.greenhouse.io",), T0, kind="link")
    v.offer(mail("Confirm: https://acme.greenhouse.io/verify?t=abc", T0 + timedelta(seconds=1)))
    assert v.status(good.challenge_id, T0) is VerificationStatus.READY
    bad = v.open("p", MAILBOX, ("greenhouse-mail.io",), ("acme.greenhouse.io",), T0, kind="link")
    v.offer(mail("Confirm: https://acme.greenhouse.io.evil.example/verify", T0 + timedelta(seconds=1), mid="x"))
    assert v.status(bad.challenge_id, T0) is VerificationStatus.REJECTED
    assert "abc" not in repr(good)  # value hidden from repr


@pytest.mark.parametrize("outcome", [Outcome.CAPTCHA, Outcome.MFA, Outcome.LOCKED_BY_PORTAL, Outcome.UNEXPECTED])
def test_human_challenges_are_handed_off_not_bypassed(outcome: Outcome) -> None:
    rig, portal = Rig(), FakePortal(existence="exists", login_outcomes=[outcome])
    rig.secrets.put(password_ref(SessionContext(SPEC.portal_id, CAND)), "pw")
    r = rig.broker.ensure_authenticated(SPEC, portal, CAND)
    assert r.status is AuthStatus.HUMAN_ACTION_REQUIRED and portal.calls.count("login") == 1


def test_terms_on_registration_need_owner() -> None:
    rig, portal = Rig(), FakePortal(existence="absent", register_outcome=Outcome.TERMS_REQUIRED)
    spec = PortalSpec(**{**SPEC.__dict__, "registration_approved": True})
    assert rig.broker.ensure_authenticated(spec, portal, CAND).reason == "terms_need_owner_acceptance"


def test_portal_says_account_exists_never_resets_password() -> None:
    rig, portal = Rig(), FakePortal(existence="absent", register_outcome=Outcome.ACCOUNT_EXISTS)
    spec = PortalSpec(**{**SPEC.__dict__, "registration_approved": True})
    r = rig.broker.ensure_authenticated(spec, portal, CAND)
    assert r.reason == "portal_says_account_exists" and portal.calls == ["register"]


def test_lockout_after_repeated_bad_credentials() -> None:
    rig, portal = Rig(), FakePortal(existence="exists", login_outcomes=[])
    rig.secrets.put(password_ref(SessionContext(SPEC.portal_id, CAND)), "pw")
    reasons = [rig.broker.ensure_authenticated(SPEC, portal, CAND).reason for _ in range(MAX_FAILURES + 2)]
    assert reasons[: MAX_FAILURES - 1] == ["bad_credentials"] * (MAX_FAILURES - 1)
    assert reasons[MAX_FAILURES - 1] == "locked_until_owner_review"
    assert reasons[MAX_FAILURES:] == ["locked_until_owner_review"] * 2
    assert portal.calls.count("login") == MAX_FAILURES  # no further attempts once locked


def test_contexts_are_isolated_per_portal_and_parallel_safe() -> None:
    rig = Rig()
    specs = [PortalSpec(f"greenhouse:co{i}", MAILBOX, ("greenhouse-mail.io",), ()) for i in range(2)]
    portals = [FakePortal(existence="exists"), FakePortal(existence="exists")]
    for s in specs:
        rig.secrets.put(password_ref(SessionContext(s.portal_id, CAND)), "pw-" + s.portal_id)
    results = [None, None]

    def run(i: int) -> None:
        results[i] = rig.broker.ensure_authenticated(specs[i], portals[i], CAND)  # type: ignore[call-overload]

    ts = [threading.Thread(target=run, args=(i,)) for i in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert all(r.status is AuthStatus.AUTHENTICATED for r in results)  # type: ignore[union-attr]
    assert portals[0].seen_passwords == ["pw-greenhouse:co0"] and portals[1].seen_passwords == ["pw-greenhouse:co1"]
    s0 = rig.secrets.get(session_ref(SessionContext("greenhouse:co0", CAND)))
    s1 = rig.secrets.get(session_ref(SessionContext("greenhouse:co1", CAND)))
    assert s0 != s1 and s0 not in portals[1].valid_sessions


def test_crash_after_register_does_not_register_twice() -> None:
    rig = Rig()
    spec = PortalSpec(**{**SPEC.__dict__, "registration_approved": True})

    class CrashPortal(FakePortal):
        def register(self, ctx: SessionContext, username: str, password: str) -> Outcome:
            super().register(ctx, username, password)
            raise RuntimeError("worker died after clicking register")

    portal = CrashPortal(existence="absent")
    with pytest.raises(RuntimeError):
        rig.broker.ensure_authenticated(spec, portal, CAND)
    # Portal may now report 'unknown' (page changed). Broker knows it started registering: login, not register.
    portal.existence = "unknown"
    acct = rig.store.get(ACCOUNTS, SessionContext(spec.portal_id, CAND).key)
    assert acct is not None and acct["registration_started"] is True
    r = rig.broker.ensure_authenticated(spec, portal, CAND)
    assert portal.calls.count("register") == 1
    assert r.reason == "registration_outcome_unknown"  # owner checks the portal
