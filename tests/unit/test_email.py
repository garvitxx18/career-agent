"""M04 email: parsing, classification, correlation, polling cursor. Synthetic mail only."""

import base64
from datetime import UTC, datetime
from typing import Any

import pytest

from career_agent.domain.enums import AutomationPermission, DiscoveryPermission
from career_agent.domain.models import Company, Job
from career_agent.email.classify import EmailKind, classify, classify_by_rules
from career_agent.email.gmail_reader import EmailMessage, HistoryExpired, parse_message
from career_agent.email.ingest import CURSORS, EVENTS, MailboxIngestor
from career_agent.persistence.memory import InMemoryStore

NOW = datetime(2026, 12, 13, 6, 0, tzinfo=UTC)


def company(cid: str, name: str, domain: str) -> Company:
    return Company(
        company_id=cid,
        name=name,
        official_domain=domain,
        allowed_destinations=[],
        discovery_permission=DiscoveryPermission.DOCUMENTED_PUBLIC_API,
        application_automation_permission=AutomationPermission.UNKNOWN,
    )


COMPANIES = [company("gitlab", "GitLab", "gitlab.com"), company("coinbase", "Coinbase", "coinbase.com")]
JOBS = [
    Job(
        job_id="j1",
        company_id="gitlab",
        canonical_key="gh-internal:1",
        title="Enterprise Applications Developer",
        content_hash="h",
        fingerprint="f",
        first_seen_at=NOW,
        last_seen_at=NOW,
    ),
    Job(
        job_id="j2",
        company_id="gitlab",
        canonical_key="gh-internal:2",
        title="Senior Frontend Engineer",
        content_hash="h",
        fingerprint="f",
        first_seen_at=NOW,
        last_seen_at=NOW,
    ),
]


def msg(
    subject: str,
    text: str,
    sender: str = "no-reply@us.greenhouse-mail.io",
    name: str = "GitLab",
    mid: str = "m1",
    at: datetime = NOW,
) -> EmailMessage:
    return EmailMessage(mid, "t1", name, sender, subject, at, text)


def raw(
    mid: str,
    subject: str,
    text: str,
    sender: str = "GitLab <no-reply@us.greenhouse-mail.io>",
    ms: int = 1_765_605_600_000,
    html: bool = False,
) -> dict[str, Any]:
    data = base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")
    return {
        "id": mid,
        "threadId": "t-" + mid,
        "internalDate": str(ms),
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [{"name": "From", "value": sender}, {"name": "Subject", "value": subject}],
            "parts": [{"mimeType": "text/html" if html else "text/plain", "body": {"data": data}}],
        },
    }


# ------------------------------------------------------------------ parsing


def test_parse_message_plain_and_html() -> None:
    m = parse_message(raw("a", "Hello", "Thanks for applying"))
    assert (m.from_addr, m.from_domain, m.text) == (
        "no-reply@us.greenhouse-mail.io",
        "us.greenhouse-mail.io",
        "Thanks for applying",
    )
    assert m.received_at.tzinfo is not None
    h = parse_message(raw("b", "Hi", "<p>We <b>received</b> your application</p><script>x()</script>", html=True))
    assert "received" in h.text and "x()" not in h.text


# ------------------------------------------------------------------ rules


@pytest.mark.parametrize(
    ("subject", "text", "kind"),
    [
        ("Thank you for applying to GitLab", "We have received your application.", EmailKind.APPLICATION_RECEIVED),
        (
            "Your application",
            "Thank you for applying. Unfortunately we decided not to move forward.",
            EmailKind.REJECTION,
        ),
        (
            "Next steps",
            "We'd like to schedule an interview. Please share your availability.",
            EmailKind.INTERVIEW_REQUEST,
        ),
        ("Coding challenge", "Please complete the HackerRank assessment within 7 days.", EmailKind.ASSESSMENT),
        ("Your verification code", "Your code is 483920", EmailKind.VERIFICATION),
        ("Welcome", "Please verify your email by clicking the link below", EmailKind.VERIFICATION),
    ],
)
def test_rules(subject: str, text: str, kind: EmailKind) -> None:
    got = classify_by_rules(msg(subject, text))
    assert got is not None and got[0] is kind


def test_rejection_wins_over_thanks() -> None:
    m = msg("Update", "Thank you for your interest in GitLab. Unfortunately, the position has been filled.")
    assert classify_by_rules(m)[0] is EmailKind.REJECTION  # type: ignore[index]


def test_job_alert_from_board_is_not_an_application_event() -> None:
    m = msg("Jobs for you", "New jobs matching Backend Engineer in Pune", sender="jobalerts-noreply@linkedin.com")
    assert classify_by_rules(m)[0] is EmailKind.JOB_ALERT  # type: ignore[index]


def test_unmatched_without_model_is_other_and_reviewed() -> None:
    ev = classify(msg("Lunch?", "Want to grab lunch", sender="friend@example.org", name="Friend"), COMPANIES, JOBS)
    assert ev.kind is EmailKind.OTHER and "low_confidence" in ev.needs_review


# ------------------------------------------------------------ verification privacy


class ExplodingGateway:
    def generate(self, **_: Any) -> Any:
        raise AssertionError("verification mail must never reach a model")


def test_verification_never_reaches_model_and_keeps_no_text() -> None:
    m = msg("Your one-time passcode", "Use 771204 to sign in. Do not share it.")
    ev = classify(m, COMPANIES, JOBS, gateway=ExplodingGateway())  # type: ignore[arg-type]
    assert ev.kind is EmailKind.VERIFICATION
    assert "771204" not in repr(ev) and ev.subject_redacted == "[verification email]"
    assert ev.company_id is None and ev.job_ids == ()


# ------------------------------------------------------------ correlation


def test_correlate_company_by_display_name_and_job_by_title() -> None:
    m = msg("Thank you for applying for Enterprise Applications Developer at GitLab", "Application received.")
    ev = classify(m, COMPANIES, JOBS)
    assert ev.company_id == "gitlab" and ev.job_ids == ("j1",)


def test_correlate_company_by_sender_domain() -> None:
    m = msg(
        "Thanks for your application",
        "We have received your application.",
        sender="talent@mail.coinbase.com",
        name="Talent Team",
    )
    assert classify(m, COMPANIES, JOBS).company_id == "coinbase"


def test_interview_is_flagged_for_owner_never_answered() -> None:
    ev = classify(msg("Interview invitation - GitLab", "Book a time via calendly.com/x"), COMPANIES, JOBS)
    assert ev.kind is EmailKind.INTERVIEW_REQUEST and "owner_action_needed" in ev.needs_review


class LabelGateway:
    def __init__(self, kind: str, conf: float) -> None:
        self.kind, self.conf, self.calls = kind, conf, []

    def generate(self, **kw: Any) -> Any:
        from career_agent.email.classify import ModelEmailLabel

        self.calls.append(kw)

        class R:
            value = ModelEmailLabel(kind=self.kind, confidence=self.conf, job_title="Senior Frontend Engineer")  # type: ignore[arg-type]

        return R()


def test_model_fallback_gets_untrusted_redacted_text_only() -> None:
    gw = LabelGateway("RECRUITER_OUTREACH", 0.8)
    m = msg(
        "Quick question",
        "Hi, I'm hiring for GitLab frontend. Reach me at +91 98765 43210",
        sender="a@gitlab.com",
        name="Recruiter",
    )
    ev = classify(m, COMPANIES, JOBS, gateway=gw)  # type: ignore[arg-type]
    assert ev.kind is EmailKind.RECRUITER_OUTREACH and ev.source == "model" and ev.job_ids == ("j2",)
    call = gw.calls[0]
    assert call["trusted"] == {} and "email" in call["untrusted"] and call["task"] == "email_classify"


# ------------------------------------------------------------ polling


class FakeGmail:
    def __init__(self, msgs: list[dict[str, Any]]) -> None:
        self.msgs = {m["id"]: m for m in msgs}
        self.hist = "100"
        self.queries: list[str] = []
        self.expired = False
        self.pending: list[str] = []

    def list_ids(self, query: str, max_results: int) -> list[str]:
        self.queries.append(query)
        return list(self.msgs)[:max_results]

    def get(self, message_id: str) -> dict[str, Any]:
        return self.msgs[message_id]

    def history(self, start_history_id: str) -> tuple[list[str], str]:
        if self.expired:
            raise HistoryExpired(start_history_id)
        ids, self.pending = self.pending, []
        return ids, self.hist

    def current_history_id(self) -> str:
        return self.hist


def test_poll_initial_then_incremental_then_expired() -> None:
    store = InMemoryStore()
    seen: list[str] = []
    api = FakeGmail(
        [raw("a", "Thank you for applying to GitLab", "received"), raw("b", "Your verification code", "Code: 123456")]
    )
    ing = MailboxIngestor(
        api, store, "Jobs@Example.com", COMPANIES, lambda: JOBS, verification_sink=lambda m: seen.append(m.message_id)
    )
    r1 = ing.poll()
    assert (r1.fetched, r1.new_events, r1.verification) == (2, 2, 1) and seen == ["b"]
    assert store.get(CURSORS, "jobs@example.com") == {"history_id": "100"}
    stored = store.get(EVENTS, "b")
    assert stored is not None and "123456" not in str(stored)
    assert "text" not in store.get(EVENTS, "a")  # type: ignore[operator]

    api.msgs["c"] = raw("c", "Update", "Unfortunately we will not be moving forward")
    api.pending, api.hist = ["c", "a"], "120"
    r2 = ing.poll()
    assert (r2.fetched, r2.new_events, r2.duplicates) == (1, 1, 1)
    assert store.get(EVENTS, "c")["kind"] == "REJECTION"  # type: ignore[index]

    api.expired = True
    r3 = ing.poll()
    assert r3.cursor_reset and r3.new_events == 0 and r3.duplicates == 3
    assert api.queries[-1].startswith("newer_than:3d")


def test_cursor_not_advanced_when_processing_crashes() -> None:
    store = InMemoryStore()
    api = FakeGmail([raw("a", "Thank you for applying", "x")])

    def boom(_: EmailMessage) -> None:
        raise RuntimeError("crash")

    api.msgs["v"] = raw("v", "Your verification code", "Code 111111")
    ing = MailboxIngestor(api, store, "me@x.com", COMPANIES, lambda: JOBS, verification_sink=boom)
    with pytest.raises(RuntimeError):
        ing.poll()
    assert store.get(CURSORS, "me@x.com") is None  # next poll re-reads; event dedupe keeps it idempotent


@pytest.mark.parametrize("sender", ["no-reply@accounts.google.com", "CloudPlatform-noreply@google.com"])
def test_own_account_notices_are_other_without_review(sender: str) -> None:
    ev = classify(
        msg("Security alert", "Thank you for your payment", sender=sender, name="Google"),
        COMPANIES,
        JOBS,
        gateway=ExplodingGateway(),
    )  # type: ignore[arg-type]
    assert ev.kind is EmailKind.OTHER and ev.needs_review == () and ev.source == "rules"


def test_google_verification_code_still_routed_to_broker() -> None:
    ev = classify(
        msg("Your verification code", "G-123456 is your code", sender="no-reply@accounts.google.com"), COMPANIES, JOBS
    )
    assert ev.kind is EmailKind.VERIFICATION


def test_person_at_google_is_not_an_account_notice() -> None:
    ev = classify(
        msg(
            "Opportunity at Google",
            "I'm a recruiter, would you be open to a chat?",
            sender="jane.recruiter@google.com",
            name="Jane",
        ),
        COMPANIES,
        JOBS,
    )
    assert ev.source != "rules" or ev.kind is not EmailKind.OTHER or ev.needs_review
