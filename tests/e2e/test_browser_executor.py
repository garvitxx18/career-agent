"""M05 browser executor against the synthetic portal. No real site is contacted."""

from __future__ import annotations

import asyncio
import hashlib
import os
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import Error as PlaywrightError

from career_agent.browser.executor import DraftResult, FormExecutor, SubmitApproval
from career_agent.browser.guard import GuardMode, NetworkGuard
from career_agent.browser.launch import browser_session, guarded_context
from career_agent.browser.mapping import AnswerSource
from career_agent.domain.enums import AdapterStatus
from career_agent.domain.profile import CandidateProfile, load_profile

from .fake_portal import FakePortal

TODAY = date(2026, 12, 14)
NOW = datetime(2026, 12, 14, 6, tzinfo=UTC)
CONSENT = "I agree to the privacy notice"
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _profile(**answers: str) -> CandidateProfile:
    base = load_profile(FIXTURES / "profile_example.yaml")
    return base.model_copy(
        update={
            "identity": base.identity.model_copy(
                update={
                    "phone": "+91 90000 00000",
                    "links": {**base.identity.links, "linkedin": "https://linkedin.com/in/example"},
                }
            ),
            "work_authorization": base.work_authorization.model_copy(
                update={"by_country": {"IN": "yes"}, "other_countries": "no"}
            ),
            "approved_answers": dict(answers),
        }
    )


@pytest.fixture(scope="module")
def portal() -> Any:
    p = FakePortal().start()
    yield p
    p.stop()


@pytest.fixture
def resume(tmp_path: Path) -> tuple[Path, str]:
    f = tmp_path / "resume.pdf"
    f.write_bytes(b"%PDF-1.4\n% synthetic test resume\n%%EOF\n")
    return f, hashlib.sha256(f.read_bytes()).hexdigest()


def run(
    portal: FakePortal,
    scenario: Callable[[FormExecutor, NetworkGuard], Awaitable[Any]],
    profile: CandidateProfile | None = None,
    mode: GuardMode = GuardMode.DRY_RUN,
    resume: tuple[Path, str] | None = None,
    country: str | None = "IN",
) -> Any:
    async def main() -> Any:
        try:
            cm = browser_session()
            browser = await cm.__aenter__()
        except PlaywrightError as exc:
            if os.environ.get("CI"):
                raise
            pytest.skip(f"no Chromium available: {str(exc).splitlines()[0][:80]}")
        try:
            guard = NetworkGuard(frozenset({portal.netloc}), mode)
            async with guarded_context(browser, guard) as ctx:
                page = await ctx.new_page()
                ex = FormExecutor(
                    page,
                    guard,
                    profile or _profile(),
                    resume[0] if resume else None,
                    resume[1] if resume else None,
                    country,
                    TODAY,
                )
                return await scenario(ex, guard)
        finally:
            await cm.__aexit__(None, None, None)

    return asyncio.run(main())


def sources(r: DraftResult) -> dict[str, AnswerSource]:
    return {p.label: p.source for p in r.plan.fields}


# ------------------------------------------------------------------ inspect / plan


def test_inspect_only_reads_structure_and_types_nothing(portal: FakePortal) -> None:
    async def s(ex: FormExecutor, g: NetworkGuard) -> Any:
        r = await ex.draft(portal.base + "/job/simple", fill=False)
        return r, await ex._page.eval_on_selector("#first_name", "e => e.value")

    r, typed = run(portal, s, mode=GuardMode.READ_ONLY)
    assert r.status is AdapterStatus.SUPPORTED and r.reason == "inspected" and typed == ""
    labels = [f.label for f in r.steps[0].fields]
    assert "Company website" not in labels  # honeypot is invisible, never planned
    src = sources(r)
    assert src["First Name"] is AnswerSource.PROFILE and src["Resume/CV"] is AnswerSource.RESUME_FILE
    assert src["Gender"] is AnswerSource.MANUAL_SENSITIVE and src[CONSENT] is AnswerSource.MANUAL_DECLARATION
    assert src["Will you now or in the future require visa sponsorship?"] is AnswerSource.WORK_AUTH
    req = {f.label: f.required for f in r.steps[0].fields}
    assert req["First Name"] and not req["Phone"] and req["Will you now or in the future require visa sponsorship?"]
    assert repr(r.plan).count("Example Candidate") == 0  # values are hidden from repr
    assert portal.submissions == []


# ------------------------------------------------------------------ draft fill (dry run)


def test_dry_run_fills_but_nothing_is_sent_even_if_submit_clicked(portal: FakePortal, resume: Any) -> None:
    async def s(ex: FormExecutor, g: NetworkGuard) -> Any:
        r = await ex.draft(portal.base + "/job/simple")
        vals = await ex._page.evaluate(
            "() => ({f: first_name.value, e: email.value, n: notice.value, hp: company_website.value,"
            " sp: document.querySelector('input[name=sponsorship]:checked')?.value,"
            " file: resume.files.length, gender: gender.value, consent: consent.checked})"
        )
        # A bug that forces a send in dry run: native submit (skips browser validation) and a script POST.
        await ex._page.evaluate("() => { fetch('/apply', {method: 'POST', body: 'x=1'}).catch(() => {}); }")
        await ex._page.evaluate("() => document.querySelector('form').submit()")
        await ex._page.wait_for_timeout(500)
        return r, vals, g.blocked("blocked_write")

    before = len(portal.submissions)
    r, v, blocked = run(portal, s, resume=resume)
    assert len(blocked) >= 2
    assert v == {
        "f": "Example",
        "e": "candidate@example.com",
        "n": "30 days",
        "hp": "",
        "sp": "no",
        "file": 1,
        "gender": "",
        "consent": False,
    }
    assert r.status is AdapterStatus.HUMAN_ACTION_REQUIRED and r.reason == "owner_answers_needed"
    assert [p.label for p in r.plan.needs_owner] == [CONSENT]
    assert len(portal.submissions) == before  # guard aborted the POST


def test_conditional_field_revealed_and_routed_to_owner(portal: FakePortal, resume: Any) -> None:
    async def s(ex: FormExecutor, g: NetworkGuard) -> Any:
        return await ex.draft(portal.base + "/job/simple")

    r = run(portal, s, resume=resume, country="US")  # owner: needs sponsorship outside India
    src = sources(r)
    assert src["Will you now or in the future require visa sponsorship?"] is AnswerSource.WORK_AUTH
    assert src["Which visa type would you need?"] is AnswerSource.MISSING  # free text: owner's call
    assert {p.label for p in r.plan.needs_owner} == {CONSENT, "Which visa type would you need?"}


def test_unknown_country_never_guesses_work_authorization(portal: FakePortal, resume: Any) -> None:
    r = run(portal, lambda ex, g: ex.draft(portal.base + "/job/simple"), resume=resume, country=None)
    assert sources(r)["Will you now or in the future require visa sponsorship?"] is AnswerSource.MISSING


def test_multistep_form(portal: FakePortal, resume: Any) -> None:
    r = run(
        portal,
        lambda ex, g: ex.draft(portal.base + "/job/multistep"),
        resume=resume,
        profile=_profile(**{CONSENT: "Yes"}),
    )
    assert len(r.steps) == 2 and r.steps[0].has_next and r.steps[-1].submit_label
    assert r.status is AdapterStatus.SUPPORTED, (r.reason, r.problems)


def test_combobox(portal: FakePortal, resume: Any) -> None:
    async def s(ex: FormExecutor, g: NetworkGuard) -> Any:
        r = await ex.draft(portal.base + "/job/combobox")
        return r, await ex._page.eval_on_selector("#country", "e => e.value")

    r, value = run(portal, s, resume=resume, profile=_profile(Country="India"))
    assert value == "India" and r.status is AdapterStatus.SUPPORTED, (r.reason, r.problems)


def test_unknown_required_question_needs_owner(portal: FakePortal) -> None:
    r = run(portal, lambda ex, g: ex.draft(portal.base + "/job/unknown"))
    assert r.status is AdapterStatus.HUMAN_ACTION_REQUIRED
    assert [p.label for p in r.plan.needs_owner] == ["Why do you want to work here?"]


@pytest.mark.parametrize(
    ("path", "status", "reason"),
    [
        ("/job/captcha", AdapterStatus.HUMAN_ACTION_REQUIRED, "captcha"),
        ("/job/login", AdapterStatus.AUTH_REQUIRED, "login_required"),
        ("/job/noform", AdapterStatus.UNSUPPORTED, "no_form"),
        ("/job/redirect", AdapterStatus.POLICY_BLOCKED, "blocked_navigation"),
    ],
)
def test_blockers(portal: FakePortal, path: str, status: AdapterStatus, reason: str) -> None:
    async def s(ex: FormExecutor, g: NetworkGuard) -> Any:
        r = await ex.draft(portal.base + path)
        return r, await ex._page.evaluate("() => document.querySelector('#first_name')?.value ?? null")

    r, typed = run(portal, s)
    assert (r.status, r.reason) == (status, reason)
    assert typed in (None, "")  # nothing typed on a blocked page


# ------------------------------------------------------------------ submit gate


def _approved(r: DraftResult, minutes: int = 30) -> SubmitApproval:
    return SubmitApproval("appr-1", r.plan.digest(), NOW + timedelta(minutes=minutes))


def test_approved_submit_sends_once_with_exact_resume(portal: FakePortal, resume: Any) -> None:
    async def s(ex: FormExecutor, g: NetworkGuard) -> Any:
        r = await ex.draft(portal.base + "/job/simple")
        res = await ex.submit(_approved(r), lambda: True, NOW)
        again = await ex.submit(_approved(r), lambda: True, NOW)
        return r, res, again, g

    before = len(portal.submissions)
    r, res, again, g = run(portal, s, mode=GuardMode.SUBMIT, resume=resume, profile=_profile(**{CONSENT: "Yes"}))
    assert r.status is AdapterStatus.SUPPORTED
    assert res.status is AdapterStatus.CONFIRMED and res.evidence["phrase"]
    assert res.evidence["final_url"].endswith("/thanks")
    assert again.reason == "already_attempted_reconcile_first"
    new = portal.submissions[before:]
    assert len(new) == 1 and new[0].files == {"resume": resume[1]}
    assert new[0].fields["first_name"] == "Example" and new[0].fields.get("company_website", "") == ""
    assert "gender" not in new[0].fields or new[0].fields["gender"] == ""
    assert [e.kind for e in g.events if "write" in e.kind] == ["allowed_write"]


@pytest.mark.parametrize("case", ["digest", "expired", "kill_switch", "guard_mode", "needs_owner"])
def test_submit_refusals_send_nothing(portal: FakePortal, resume: Any, case: str) -> None:
    mode = GuardMode.DRY_RUN if case == "guard_mode" else GuardMode.SUBMIT
    profile = _profile() if case == "needs_owner" else _profile(**{CONSENT: "Yes"})

    async def s(ex: FormExecutor, g: NetworkGuard) -> Any:
        r = await ex.draft(portal.base + "/job/simple")
        appr = _approved(r)
        if case == "digest":
            appr = SubmitApproval("a", "0" * 64, appr.expires_at)
        if case == "expired":
            appr = _approved(r, minutes=-1)
        return await ex.submit(appr, lambda: case != "kill_switch", NOW)

    before = len(portal.submissions)
    res = run(portal, s, mode=mode, resume=resume, profile=profile)
    assert res.status in (AdapterStatus.POLICY_BLOCKED, AdapterStatus.HUMAN_ACTION_REQUIRED), res
    assert len(portal.submissions) == before


def test_approval_invalidated_by_changed_answers(portal: FakePortal, resume: Any) -> None:
    async def s(ex: FormExecutor, g: NetworkGuard) -> Any:
        return (await ex.draft(portal.base + "/job/simple")).plan.digest()

    d1 = run(portal, s, resume=resume, profile=_profile(**{CONSENT: "Yes"}))
    d2 = run(portal, s, resume=resume, profile=_profile(**{CONSENT: "Yes", "Phone": "+91 91111 11111"}))
    assert d1 != d2


def test_no_confirmation_is_submission_unknown(portal: FakePortal, resume: Any) -> None:
    async def s(ex: FormExecutor, g: NetworkGuard) -> Any:
        r = await ex.draft(portal.base + "/job/slow")
        return await ex.submit(_approved(r), lambda: True, NOW, confirm_timeout_ms=1_000)

    before = len(portal.submissions)
    res = run(portal, s, mode=GuardMode.SUBMIT, resume=resume, profile=_profile(**{CONSENT: "Yes"}))
    assert res.status is AdapterStatus.SUBMISSION_UNKNOWN
    assert len(portal.submissions) == before + 1  # it WAS sent: exactly why "unknown" must never be retried


# ------------------------------------------------------------------ shapes seen on real forms (2026-12-14)


def test_closed_job_redirect_to_board_is_not_a_form(portal: FakePortal) -> None:
    r = run(portal, lambda ex, g: ex.draft(portal.base + "/job/closed", fill=False), mode=GuardMode.READ_ONLY)
    assert (r.status, r.reason) == (AdapterStatus.UNSUPPORTED, "job_closed_or_moved")


def test_greenhouse_style_form(portal: FakePortal, resume: Any) -> None:
    async def s(ex: FormExecutor, g: NetworkGuard) -> Any:
        r = await ex.draft(portal.base + "/job/gh-style")
        vals = await ex._page.evaluate(
            "() => ({sp: q_sponsor.value, c: q_country.value, ag: q_agreements.value, g: q_gender.value,"
            " file: resume.files.length, cover: cover_letter.files.length})"
        )
        return r, vals

    r, v = run(portal, s, resume=resume)
    by = {p.label: p for p in r.plan.fields}
    assert by["Resume/CV"].source is AnswerSource.RESUME_FILE and by["Resume/CV"].required
    assert by["Cover Letter"].source is AnswerSource.SKIP_OPTIONAL
    agreements = next(p for label, p in by.items() if label.startswith("Are you subject"))
    assert agreements.source is AnswerSource.MISSING  # never the employer's name
    assert by["What is your current country of residence?"].source is AnswerSource.PROFILE
    assert by["Gender"].source is AnswerSource.MANUAL_SENSITIVE
    assert v == {"sp": "No", "c": "India", "ag": "", "g": "", "file": 1, "cover": 0}  # no answer bank: left blank
    assert [p.label for p in r.plan.needs_owner] == [agreements.label]


def test_lever_style_labels_are_clean(portal: FakePortal) -> None:
    r = run(portal, lambda ex, g: ex.draft(portal.base + "/job/lever-style", fill=False), mode=GuardMode.READ_ONLY)
    fields = {f.label: f for f in r.steps[0].fields}
    assert set(fields) == {"Resume/CV", "Full name", "Email", "Current location", "Current company"}
    assert fields["Resume/CV"].required and fields["Full name"].required and not fields["Current location"].required


def test_greenhouse_style_with_answer_bank(portal: FakePortal, resume: Any) -> None:
    import yaml

    from career_agent.domain.answers import AnswerBank

    data = yaml.safe_load((FIXTURES.parents[1] / "config" / "answer_bank.template.yaml").read_text())
    data["history"]["employment_agreements_or_noncompete"] = "no"
    data["work_authorization"] = {"IN": "yes", "other_countries": "no"}
    bank = AnswerBank.model_validate(data)

    async def s(ex: FormExecutor, g: NetworkGuard) -> Any:
        ex._bank = bank
        r = await ex.draft(portal.base + "/job/gh-style")
        vals = await ex._page.evaluate(
            "() => ({ag: q_agreements.value, g: q_gender.value, v: q_veteran.value, sp: q_sponsor.value,"
            " pc: phone_country.value})"
        )
        return r, vals

    before = len(portal.submissions)
    r, v = run(portal, s, resume=resume)
    assert v == {
        "ag": "No",
        "g": "Decline to self-identify",
        "v": "I don't wish to answer",
        "sp": "No",
        "pc": "India +91",
    }
    labels = {p.label for p in r.plan.fields}
    assert {"Resume/CV", "Cover Letter"} <= labels and "Enter manually" not in labels
    assert r.status is AdapterStatus.SUPPORTED, (r.reason, r.problems, [p.label for p in r.plan.needs_owner])
    assert len(portal.submissions) == before  # dry run
