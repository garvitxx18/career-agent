"""Authentication broker and state machine (charter §7, ADR-0003).

CHECK_SESSION -> AUTHENTICATED, or
CHECK_ACCOUNT -> LOGIN | APPROVED_REGISTRATION -> VERIFICATION_PENDING -> AUTHENTICATED,
otherwise HUMAN_ACTION_REQUIRED | POLICY_BLOCKED | FAILED.

Rules enforced here:
  * Unknown account existence never triggers registration (no duplicate accounts).
  * Registration only with an owner approval for that portal, terms included.
  * CAPTCHA, interactive MFA, SMS/phone, passkeys and unexpected pages -> human, no bypass attempts.
  * No automatic password reset. Repeated failures lock the portal until the owner reviews.
  * Sessions are isolated per (portal tenant, candidate) and stored as secrets.
  * AuthResult never contains passwords, cookies, codes or links.
"""

from __future__ import annotations

import secrets as pysecrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol

from career_agent.auth.secrets import SecretRef, SecretStore
from career_agent.auth.verification import VerificationBroker, VerificationStatus
from career_agent.domain.models import utcnow
from career_agent.persistence.base import DocumentStore, Transaction

ACCOUNTS = "portal_accounts"  # metadata + secret references only
MAX_FAILURES = 3


class AuthStatus(StrEnum):
    AUTHENTICATED = "AUTHENTICATED"
    HUMAN_ACTION_REQUIRED = "HUMAN_ACTION_REQUIRED"
    POLICY_BLOCKED = "POLICY_BLOCKED"
    FAILED = "FAILED"


class Outcome(StrEnum):
    OK = "OK"
    BAD_CREDENTIALS = "BAD_CREDENTIALS"
    VERIFICATION_REQUIRED = "VERIFICATION_REQUIRED"
    CAPTCHA = "CAPTCHA"
    MFA = "MFA"  # interactive MFA, SMS, phone, passkey
    TERMS_REQUIRED = "TERMS_REQUIRED"
    ACCOUNT_EXISTS = "ACCOUNT_EXISTS"
    LOCKED_BY_PORTAL = "LOCKED_BY_PORTAL"
    UNEXPECTED = "UNEXPECTED"


@dataclass(frozen=True)
class SessionContext:
    portal_id: str  # e.g. "workday:ms.wd5/External"
    candidate_id: str

    @property
    def key(self) -> str:
        return f"{self.portal_id}|{self.candidate_id}"


@dataclass(frozen=True)
class PortalSpec:
    portal_id: str
    login_username: str  # the dedicated mailbox
    sender_domains: tuple[str, ...]  # expected verification senders
    link_hosts: tuple[str, ...]  # allowed verification link hosts
    registration_approved: bool = False  # owner approval, per portal
    terms_accepted_by_owner: bool = False


class PortalDriver(Protocol):
    """Implemented by browser adapters (M05). Receives secrets only through these calls."""

    def restore_session(self, ctx: SessionContext, blob: str) -> bool: ...
    def account_status(self, ctx: SessionContext) -> str: ...  # "exists" | "absent" | "unknown"
    def login(self, ctx: SessionContext, username: str, password: str) -> Outcome: ...
    def register(self, ctx: SessionContext, username: str, password: str) -> Outcome: ...
    def submit_verification(self, ctx: SessionContext, value: str) -> Outcome: ...
    def export_session(self, ctx: SessionContext) -> str: ...


@dataclass(frozen=True)
class AuthResult:
    status: AuthStatus
    reason: str
    steps: tuple[str, ...] = ()


def password_ref(ctx: SessionContext) -> SecretRef:
    return SecretRef(f"portal:password:{ctx.key}")


def session_ref(ctx: SessionContext) -> SecretRef:
    return SecretRef(f"portal:session:{ctx.key}")


class AuthBroker:
    def __init__(
        self,
        secrets: SecretStore,
        store: DocumentStore,
        verifier: VerificationBroker,
        allowed: Callable[[str], bool],  # policy hook: e.g. kill switch + portal permission
        poll_mail: Callable[[], None],  # runs the mailbox ingestor (verification sink -> verifier)
        clock: Callable[[], datetime] = utcnow,
        verification_polls: int = 6,
    ) -> None:
        self._secrets = secrets
        self._store = store
        self._verifier = verifier
        self._allowed = allowed
        self._poll = poll_mail
        self._now = clock
        self._polls = verification_polls

    # ----------------------------------------------------------- public

    def ensure_authenticated(self, spec: PortalSpec, driver: PortalDriver, candidate_id: str) -> AuthResult:
        ctx = SessionContext(spec.portal_id, candidate_id)
        steps: list[str] = ["CHECK_POLICY"]
        if not self._allowed(spec.portal_id):
            return AuthResult(AuthStatus.POLICY_BLOCKED, "policy denies authentication for this portal", tuple(steps))
        acct = self._account(ctx)
        if acct.get("failures", 0) >= MAX_FAILURES:
            return AuthResult(AuthStatus.HUMAN_ACTION_REQUIRED, "locked_until_owner_review", tuple(steps))

        steps.append("CHECK_SESSION")
        blob = self._secrets.get(session_ref(ctx))
        if blob and driver.restore_session(ctx, blob):
            return AuthResult(AuthStatus.AUTHENTICATED, "session_restored", tuple(steps))

        steps.append("CHECK_ACCOUNT")
        existence = driver.account_status(ctx)
        password = self._secrets.get(password_ref(ctx))
        if acct.get("registration_started") and not acct.get("registered"):
            # A previous run died mid-registration; the portal may or may not have the account.
            return self._human(ctx, "registration_outcome_unknown", steps)
        if existence == "exists" or (existence == "unknown" and acct.get("registered")):
            if password is None:
                return self._human(ctx, "account_exists_but_no_stored_password", steps)
            steps.append("LOGIN")
            outcome = driver.login(ctx, spec.login_username, password)
        elif existence == "absent" and not acct.get("registered"):
            if not spec.registration_approved:
                return self._human(ctx, "registration_needs_owner_approval", steps)
            steps.append("APPROVED_REGISTRATION")
            password = pysecrets.token_urlsafe(24) + "!a1"  # unique per portal, never shown anywhere
            self._secrets.put(password_ref(ctx), password)
            self._mark(ctx, registration_started=True)
            outcome = driver.register(ctx, spec.login_username, password)
            if outcome is Outcome.TERMS_REQUIRED and not spec.terms_accepted_by_owner:
                return self._human(ctx, "terms_need_owner_acceptance", steps)
            if outcome is Outcome.ACCOUNT_EXISTS:
                return self._human(ctx, "portal_says_account_exists", steps)  # never reset passwords
            if outcome in (Outcome.OK, Outcome.VERIFICATION_REQUIRED):
                self._mark(ctx, registered=True)
        else:
            # "unknown" with no record of registering: never risk a duplicate account
            return self._human(ctx, "account_existence_unknown", steps)

        return self._finish(spec, driver, ctx, outcome, steps)

    # ---------------------------------------------------------- helpers

    def _finish(
        self, spec: PortalSpec, driver: PortalDriver, ctx: SessionContext, outcome: Outcome, steps: list[str]
    ) -> AuthResult:
        if outcome is Outcome.VERIFICATION_REQUIRED:
            steps.append("VERIFICATION_PENDING")
            ch = self._verifier.open(
                spec.portal_id, spec.login_username, spec.sender_domains, spec.link_hosts, issued_at=self._now()
            )
            for _ in range(self._polls):
                self._poll()
                st = self._verifier.status(ch.challenge_id, self._now())
                if st is not VerificationStatus.PENDING:
                    break
            if st is not VerificationStatus.READY:
                return self._human(ctx, f"verification_{st.lower()}", steps)
            outcome = driver.submit_verification(ctx, self._verifier.consume(ch.challenge_id))

        if outcome is Outcome.OK:
            self._secrets.put(session_ref(ctx), driver.export_session(ctx))
            self._mark(ctx, failures=0)
            steps.append("AUTHENTICATED")
            return AuthResult(AuthStatus.AUTHENTICATED, "signed_in", tuple(steps))
        if outcome is Outcome.BAD_CREDENTIALS:
            failures = self._account(ctx).get("failures", 0) + 1
            self._mark(ctx, failures=failures)
            reason = "locked_until_owner_review" if failures >= MAX_FAILURES else "bad_credentials"
            return AuthResult(AuthStatus.FAILED, reason, tuple(steps))
        if outcome in (Outcome.CAPTCHA, Outcome.MFA, Outcome.LOCKED_BY_PORTAL, Outcome.TERMS_REQUIRED):
            return self._human(ctx, outcome.lower(), steps)
        return self._human(ctx, "unexpected_portal_state", steps)

    def _human(self, ctx: SessionContext, reason: str, steps: list[str]) -> AuthResult:
        self._mark(ctx, last_human_reason=reason)
        return AuthResult(AuthStatus.HUMAN_ACTION_REQUIRED, reason, (*steps, "HUMAN_ACTION_REQUIRED"))

    def _account(self, ctx: SessionContext) -> dict[str, Any]:
        return self._store.get(ACCOUNTS, ctx.key) or {}

    def _mark(self, ctx: SessionContext, **fields: object) -> None:
        def _tx(tx: Transaction) -> None:
            doc = tx.get(ACCOUNTS, ctx.key) or {
                "portal_id": ctx.portal_id,
                "candidate_id": ctx.candidate_id,
                "password_ref": str(password_ref(ctx)),
                "session_ref": str(session_ref(ctx)),
            }
            tx.set(ACCOUNTS, ctx.key, {**doc, **fields, "updated_at": self._now().isoformat()})

        self._store.run_transaction(_tx)
