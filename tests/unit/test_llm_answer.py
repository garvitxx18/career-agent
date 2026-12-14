"""Gemini drafts for questions with no saved answer: facts only, never for owner-only topics."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from career_agent.browser.llm_answer import Draft, LlmAnswerDrafter, eligible
from career_agent.browser.schema import FieldKind, FormField
from career_agent.domain.profile import load_profile
from career_agent.matching.prefilter import Gate, prefilter

ROOT = Path(__file__).resolve().parents[2]
PROFILE = load_profile(ROOT / "tests" / "fixtures" / "profile_example.yaml")
FACT = PROFILE.facts[0]


class FakeGateway:
    def __init__(self, draft: Draft) -> None:
        self.draft, self.calls = draft, []

    def generate(self, **kw: Any) -> Any:
        self.calls.append(kw)

        class R:
            value = self.draft

        return R()


def field(label: str, kind: FieldKind = FieldKind.TEXTAREA, options: list[str] | None = None) -> FormField:
    return FormField(key="#q", label=label, kind=kind, required=True, options=options or [])


def drafter(d: Draft) -> tuple[LlmAnswerDrafter, FakeGateway]:
    gw = FakeGateway(d)
    return LlmAnswerDrafter(gw, "m", PROFILE, "Backend Engineer", "Acme", "We build payments."), gw  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "label",
    [
        "Will you require visa sponsorship?",
        "Expected salary",
        "When can you start?",
        "Years of Java experience",
        "Gender",
        "I certify the above is true",
        "Phone number",
        "LinkedIn URL",
        "Have you previously worked here?",
        "Are you willing to relocate?",
        "Do you have a criminal record?",
        "Notice period",
    ],
)
def test_owner_only_questions_never_reach_gemini(label: str) -> None:
    assert not eligible(field(label))
    d, gw = drafter(Draft(answer="x", fact_ids=[FACT.fact_id], confidence=0.99))
    assert d(field(label)) is None and gw.calls == []


def test_answer_from_facts_is_accepted_and_contact_details_not_sent() -> None:
    d, gw = drafter(Draft(answer=FACT.text, fact_ids=[FACT.fact_id], confidence=0.9))
    out = d(field("Describe a project you are proud of"))
    assert out is not None and out.value == FACT.text and out.fact_ids == (FACT.fact_id,)
    sent = repr(gw.calls[0])
    assert PROFILE.identity.email not in sent and (PROFILE.identity.phone or "@@") not in sent
    d(field("Describe a project you are proud of"))
    assert len(gw.calls) == 1  # cached


@pytest.mark.parametrize(
    "draft",
    [
        Draft(answer="I cut latency by 97% at a company with 4000 engineers.", fact_ids=["F.x"], confidence=0.9),
        Draft(answer="I built it in Haskell and Erlang.", fact_ids=[FACT.fact_id], confidence=0.9),
        Draft(answer="Good answer", fact_ids=[], confidence=0.9),
        Draft(answer="Good answer", fact_ids=[FACT.fact_id], confidence=0.4),
        Draft(answer=None, fact_ids=[FACT.fact_id], confidence=0.9),
    ],
)
def test_unbacked_or_unsure_drafts_go_to_owner(draft: Draft) -> None:
    d, _ = drafter(draft)
    assert d(field("Describe a project you are proud of")) is None


def test_option_question_picks_only_an_offered_option() -> None:
    d, _ = drafter(Draft(option="yes", fact_ids=[FACT.fact_id], confidence=0.9))
    out = d(field("Do you have experience building backend services?", FieldKind.SELECT, ["Yes", "No"]))
    assert out is not None and out.value == "Yes"
    d2, _ = drafter(Draft(option="Maybe", fact_ids=[FACT.fact_id], confidence=0.9))
    assert d2(field("Do you have experience building backend services?", FieldKind.SELECT, ["Yes", "No"])) is None


def test_open_dropdown_only_for_yes_no_questions() -> None:
    d, gw = drafter(Draft(option="Yes", fact_ids=[FACT.fact_id], confidence=0.9))
    assert d(field("Which team interests you most", FieldKind.COMBOBOX)) is None and gw.calls == []


@pytest.mark.parametrize(
    ("years_text", "gate"),
    [
        ("5+ years of experience", Gate.SKIP),
        ("4 years of experience", Gate.SKIP),
        ("3+ years of experience", Gate.PASS),
        ("2-4 years of experience", Gate.PASS),
    ],
)
def test_owner_three_year_limit(years_text: str, gate: Gate) -> None:
    from tests.discovery_helpers import company
    from tests.unit.test_matching import PROFILE as MATCH_PROFILE
    from tests.unit.test_matching import TODAY, job

    limited = MATCH_PROFILE.model_copy(
        update={"preferences": MATCH_PROFILE.preferences.model_copy(update={"max_required_years": 3})}
    )
    result = prefilter(job(desc=f"Java, Spring Boot, Kafka. {years_text}."), company(), limited, TODAY)
    assert result.gate is gate, result.reasons
