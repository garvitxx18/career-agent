"""Assisted apply window on the synthetic portal. The test plays the owner (clicks Next/Submit, edits, closes)."""

from __future__ import annotations

import asyncio
import hashlib
import os
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml
from playwright.async_api import Error as PlaywrightError

from career_agent.browser.assisted import AssistedSession
from career_agent.domain.answers import AnswerBank
from career_agent.domain.profile import load_profile

from .fake_portal import FakePortal

ROOT = Path(__file__).resolve().parents[2]
BASE = load_profile(ROOT / "tests" / "fixtures" / "profile_example.yaml")
PROFILE = BASE.model_copy(
    update={
        "identity": BASE.identity.model_copy(update={"phone": "+91 90000 00000"}),
        "work_authorization": BASE.work_authorization.model_copy(
            update={"by_country": {"IN": "yes"}, "other_countries": "no"}
        ),
    }
)
_data = yaml.safe_load((ROOT / "config" / "answer_bank.template.yaml").read_text())
_data["sourcing"]["how_did_you_hear"] = "Company careers page"
BANK = AnswerBank.model_validate(_data)


@pytest.fixture(scope="module")
def portal() -> Any:
    p = FakePortal().start()
    yield p
    p.stop()


def session(
    portal: FakePortal, tmp_path: Path, path: str, country: str | None = "CA", allowed: frozenset[str] | None = None
) -> AssistedSession:
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4\n% synthetic\n%%EOF\n")
    return AssistedSession(
        portal.base + path,
        allowed or frozenset({portal.host}),
        PROFILE,
        BANK,
        resume,
        hashlib.sha256(resume.read_bytes()).hexdigest(),
        country,
        "Workco",
        tmp_path / "profiles",
        date(2026, 12, 14),
        headless=True,
        poll_seconds=0.2,
        max_minutes=1,
        confirm_linger_seconds=0,
    )


async def _page_when(s: AssistedSession, url_part: str, js_ready: str) -> Any:
    for _ in range(150):
        if s.context and s.context.pages:
            page = s.context.pages[-1]
            try:
                if url_part in page.url and await page.evaluate(js_ready):
                    return page
            except PlaywrightError:
                pass
        await asyncio.sleep(0.1)
    raise AssertionError(f"timed out waiting for {url_part}")


def run(coro: Any) -> Any:
    try:
        return asyncio.run(coro)
    except PlaywrightError as exc:
        if os.environ.get("CI"):
            raise
        pytest.skip(f"no Chromium: {str(exc).splitlines()[0][:80]}")


def test_workday_style_flow_owner_submits(portal: FakePortal, tmp_path: Path) -> None:
    s = session(portal, tmp_path, "/wd/login")
    before = len(portal.submissions)

    async def owner() -> dict[str, Any]:
        login = await _page_when(s, "/wd/login", "() => wd_email.value !== ''")
        seen: dict[str, Any] = {"pw": await login.evaluate("() => wd_pw.value")}
        await login.fill("#wd_pw", "owner-types-this")  # the owner signs in, not the agent
        await login.click("#signin")
        p1 = await _page_when(s, "/wd/apply/1", "() => wd_country.dataset.value === 'India'")
        seen["p1"] = await p1.evaluate(
            "() => [document.getElementById('input-1').value, document.getElementById('input-2').value,"
            " document.getElementById('input-4').value]"
        )
        await p1.click("#next")
        p2 = await _page_when(
            s,
            "/wd/apply/2",
            "() => wd_sponsor.dataset.value && wd_resume.files.length === 1"
            " && document.getElementById('input-9').value !== ''",
        )
        seen["sponsor"] = await p2.evaluate("() => wd_sponsor.dataset.value")
        seen["source"] = await p2.evaluate("() => document.getElementById('input-9').value")
        seen["subs_before_owner_click"] = len(portal.submissions)
        await p2.fill("#input-10", "Owner's own answer")
        await p2.click("text=Submit")
        return seen

    async def main() -> tuple[Any, Any]:
        return await asyncio.gather(s.run(), owner())

    outcome, seen = run(main())
    assert seen["pw"] == ""  # never types a password
    assert seen["p1"] == ["Example", "Candidate", "+91 90000 00000"]
    assert seen["sponsor"] == "Yes" and seen["source"] == "Company careers page"
    assert seen["subs_before_owner_click"] == before  # nothing sent until the owner clicked Submit
    assert outcome.status == "CONFIRMED" and "submitted" in outcome.evidence["phrase"].lower()
    assert "Why are you interested in this role?" in outcome.left_for_owner
    assert len(portal.submissions) == before + 1 and portal.submissions[-1].files["resume"]


def test_never_submits_and_respects_owner_edits(portal: FakePortal, tmp_path: Path) -> None:
    s = session(portal, tmp_path, "/wd/apply/1", country="IN")
    before = len(portal.submissions)

    async def owner() -> str:
        # wait until the window has finished its pass on this page (outlines are drawn at the end of a pass)
        p1 = await _page_when(s, "/wd/apply/1", "() => document.getElementById('input-1').style.outlineColor !== ''")
        await p1.fill("#input-1", "Garv")  # owner changes a filled value
        await asyncio.sleep(1.0)  # several watch cycles
        value: str = await p1.evaluate("() => document.getElementById('input-1').value")
        await p1.close()  # owner closes the window without submitting
        return value

    async def main() -> tuple[Any, Any]:
        return await asyncio.gather(s.run(), owner())

    outcome, value = run(main())
    assert value == "Garv"
    assert outcome.status == "CLOSED_UNCONFIRMED"
    assert len(portal.submissions) == before


def test_does_not_fill_on_another_site(portal: FakePortal, tmp_path: Path) -> None:
    other = frozenset({"jobs.example.com"})
    s = session(portal, tmp_path, "/wd/apply/1", allowed=other)
    outcome = run(s.run())
    assert outcome.status == "STOPPED" and outcome.filled == 0


def test_does_not_fill_after_leaving_the_site(portal: FakePortal, tmp_path: Path) -> None:
    s = session(portal, tmp_path, "/wd/job")

    async def owner() -> str:
        page = await _page_when(s, "/wd/job", "() => true")
        await page.goto(f"http://localhost:{portal.port}/wd/apply/1")  # a different host name
        await asyncio.sleep(1.0)
        v: str = await page.evaluate("() => document.getElementById('input-1').value")
        await page.close()
        return v

    async def main() -> tuple[Any, Any]:
        return await asyncio.gather(s.run(), owner())

    outcome, value = run(main())
    assert value == "" and outcome.filled == 0


# ---------------------------------------------------------------- cookie banners and pop-ups


async def _filled_values(page: Any) -> dict[str, Any]:
    result: dict[str, Any] = await page.evaluate(
        "() => ({consent: window.__consent, first: first_name.value, country: q_country.value})"
    )
    return result


@pytest.mark.parametrize("path", ["/job/cookies-onetrust", "/job/cookies-generic"])
def test_cookie_banner_rejected_never_accepted_then_form_filled(portal: FakePortal, tmp_path: Path, path: str) -> None:
    s = session(portal, tmp_path, path, country="IN")

    async def owner() -> dict[str, Any]:
        page = await _page_when(s, path, "() => q_country.value === 'India'")
        values = await _filled_values(page)
        await page.close()
        return values

    async def main() -> tuple[Any, Any]:
        return await asyncio.gather(s.run(), owner())

    outcome, values = run(main())
    assert values == {"consent": "rejected", "first": "Example", "country": "India"}
    assert outcome.consent_declined == 1


def test_accept_only_banner_waits_for_owner_then_fills(portal: FakePortal, tmp_path: Path) -> None:
    s = session(portal, tmp_path, "/job/cookies-accept-only", country="IN")

    async def owner() -> dict[str, Any]:
        page = await _page_when(
            s, "/job/cookies-accept-only", "() => !!document.getElementById('__career_agent_banner')"
        )
        await asyncio.sleep(1.0)  # several watch cycles with the banner up
        before = await _filled_values(page)
        note = await page.evaluate("() => document.getElementById('__career_agent_banner').textContent")
        await page.click("#ok")  # the owner decides to accept
        await _page_when(s, "/job/cookies-accept-only", "() => q_country.value === 'India'")
        after = await _filled_values(page)
        await page.close()
        return {"before": before, "note": note, "after": after}

    async def main() -> tuple[Any, Any]:
        return await asyncio.gather(s.run(), owner())

    outcome, seen = run(main())
    assert seen["before"] == {"consent": None, "first": "", "country": ""}  # nothing clicked, no tries wasted
    assert "never accept" in seen["note"]
    assert seen["after"] == {"consent": "accepted", "first": "Example", "country": "India"}
    assert outcome.consent_declined == 0 and outcome.fill_problems == []


def test_other_popup_is_left_to_owner_and_form_filled_after(portal: FakePortal, tmp_path: Path) -> None:
    s = session(portal, tmp_path, "/job/popup-alerts", country="IN")

    async def owner() -> dict[str, Any]:
        page = await _page_when(s, "/job/popup-alerts", "() => !!document.getElementById('__career_agent_banner')")
        await asyncio.sleep(0.8)
        still_open = await page.evaluate("() => !!document.getElementById('overlay')")
        await page.click("#close-popup")
        await _page_when(s, "/job/popup-alerts", "() => q_country.value === 'India'")
        values = await _filled_values(page)
        await page.close()
        return {"still_open": still_open, **values}

    async def main() -> tuple[Any, Any]:
        return await asyncio.gather(s.run(), owner())

    _, seen = run(main())
    assert seen["still_open"] is True  # not a cookie banner: the agent does not click it
    assert seen["consent"] == "closed" and seen["country"] == "India"


def test_field_the_owner_clears_is_not_refilled(portal: FakePortal, tmp_path: Path) -> None:
    s = session(portal, tmp_path, "/wd/apply/1", country="IN")

    async def owner() -> str:
        p1 = await _page_when(s, "/wd/apply/1", "() => document.getElementById('input-4').style.outlineColor !== ''")
        await p1.fill("#input-4", "")  # the owner removes the phone number on purpose
        await asyncio.sleep(1.0)
        value: str = await p1.evaluate("() => document.getElementById('input-4').value")
        await p1.close()
        return value

    async def main() -> tuple[Any, Any]:
        return await asyncio.gather(s.run(), owner())

    _, value = run(main())
    assert value == ""


def test_gemini_draft_fills_question_with_no_saved_answer(portal: FakePortal, tmp_path: Path) -> None:
    from career_agent.browser.llm_answer import DraftedAnswer

    asked: list[str] = []

    def drafter(f: Any) -> DraftedAnswer | None:
        asked.append(f.label)
        return DraftedAnswer("I build Java and Kafka backend services.", ("F.1",)) if "interested" in f.label else None

    s = session(portal, tmp_path, "/wd/apply/2", country="IN")
    s._drafter = drafter

    async def owner() -> dict[str, str]:
        p2 = await _page_when(s, "/wd/apply/2", "() => document.getElementById('input-10').value !== ''")
        seen = await p2.evaluate(
            "() => ({why: document.getElementById('input-10').value,"
            " outline: document.getElementById('input-10').style.outlineColor})"
        )
        await p2.close()
        return seen

    async def main() -> tuple[Any, Any]:
        return await asyncio.gather(s.run(), owner())

    outcome, seen = run(main())
    assert seen["why"] == "I build Java and Kafka backend services."
    assert seen["outline"] == "rgb(37, 99, 235)"  # blue: drafted, owner reads it
    assert outcome.drafted == ["Why are you interested in this role?"]
    assert "Why are you interested in this role?" not in outcome.left_for_owner
    assert all("sponsorship" not in a for a in asked)  # answered by the visa rule, never sent to the drafter


# ---------------------------------------------------------------- reaching the form from a company page


def _wait_filled(path: str) -> str:
    return "() => { const f = document.getElementById('first_name'); return !!f && f.value !== ''; }"


def test_apply_button_then_embedded_form(portal: FakePortal, tmp_path: Path) -> None:
    s = session(portal, tmp_path, "/co/job", country="IN")

    async def owner() -> str:
        page = await _page_when(s, "/job/simple", _wait_filled("/job/simple"))
        v: str = await page.evaluate("() => first_name.value")
        await page.close()
        return v

    async def main() -> tuple[Any, Any]:
        return await asyncio.gather(s.run(), owner())

    outcome, value = run(main())
    assert value == "Example" and outcome.navigation == ["apply_button", "embedded_form"]


def test_gemini_picks_odd_apply_link_but_decoys_are_refused(portal: FakePortal, tmp_path: Path) -> None:
    picks: list[list[str]] = []

    def chooser(items: list[dict[str, Any]]) -> int | None:
        picks.append([it["text"] for it in items])
        return next(it["i"] for it in items if it["text"].startswith("Join us"))

    s = session(portal, tmp_path, "/co/job-odd", country="IN")
    s._nav_chooser = chooser

    async def owner() -> str:
        page = await _page_when(s, "/job/simple", _wait_filled("/job/simple"))
        v: str = await page.evaluate("() => first_name.value")
        await page.close()
        return v

    async def main() -> tuple[Any, Any]:
        return await asyncio.gather(s.run(), owner())

    outcome, value = run(main())
    assert value == "Example" and outcome.navigation == ["gemini"]
    assert "Sign in" not in picks[0] and "Get started" in picks[0]  # forbidden controls are never even offered


def test_model_choice_of_a_forbidden_control_is_refused(portal: FakePortal, tmp_path: Path) -> None:
    s = session(portal, tmp_path, "/co/job-odd", country="IN")
    s._nav_chooser = lambda items: 0  # would be "Sign in" if it were offered; index 0 is filtered out
    s._max = 0.05  # 3 seconds

    async def main() -> Any:
        return await s.run()

    outcome = run(main())
    assert outcome.navigation == [] and outcome.filled == 0


def test_apply_link_to_another_site_is_not_followed(portal: FakePortal, tmp_path: Path) -> None:
    s = session(portal, tmp_path, "/co/job-offsite", country="IN")
    s._max = 0.05

    outcome = run(s.run())
    assert outcome.navigation == [] and outcome.filled == 0


def test_embed_url_for_greenhouse_postings() -> None:
    from career_agent.browser.assisted import embed_form_url

    assert embed_form_url("https://job-boards.greenhouse.io/coinbase/jobs/8165441") == (
        "https://job-boards.greenhouse.io/embed/job_app?for=coinbase&token=8165441",
        "https://job-boards.greenhouse.io/coinbase/jobs/8165441",
    )
    assert embed_form_url("https://jobs.lever.co/cred/abc/apply") == ("https://jobs.lever.co/cred/abc/apply", None)


def test_page_jumping_to_another_site_mid_fill_gets_nothing(portal: FakePortal, tmp_path: Path) -> None:
    s = session(portal, tmp_path, "/job/race", country="IN")
    s._max = 0.06

    async def owner() -> dict[str, str]:
        page = await _page_when(s, "localhost", "() => document.readyState === 'complete'")
        await asyncio.sleep(1.5)  # several fill passes while on the other site
        values: dict[str, str] = await page.evaluate(
            "() => ({first: first_name.value, last: last_name.value, email: email.value, phone: phone.value})"
        )
        return values

    async def main() -> tuple[Any, Any]:
        return await asyncio.gather(s.run(), owner())

    _, values = run(main())
    assert values == {"first": "", "last": "", "email": "", "phone": ""}
