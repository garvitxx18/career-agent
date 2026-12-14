"""Answer bank: loading, deterministic question matching, and the key-only LLM matcher."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from career_agent.browser.llm_match import LlmKeyMatcher
from career_agent.browser.mapping import AnswerSource, map_field
from career_agent.browser.schema import FieldKind, FormField
from career_agent.domain.answers import AnswerBank, load_answer_bank
from career_agent.domain.profile import load_profile

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "config" / "answer_bank.template.yaml"
PROFILE = load_profile(ROOT / "tests" / "fixtures" / "profile_example.yaml")
TODAY = date(2026, 12, 14)


def bank(**sections: dict[str, Any]) -> AnswerBank:
    data = yaml.safe_load(TEMPLATE.read_text())
    for name, values in sections.items():
        if isinstance(data.get(name), dict):
            data[name].update(values)
        else:
            data[name] = values
    return AnswerBank.model_validate(data)


FILLED = bank(
    location={
        "current_city": "Pune",
        "current_country": "India",
        "willing_to_relocate": True,
        "relocation_note": "Open to relocating anywhere",
        "willing_to_work_onsite": "yes",
    },
    work_authorization={"IN": "yes", "other_countries": "no"},
    availability={"earliest_start": "30 days after offer", "notice_negotiable": "no"},
    compensation={"expected_ctc_inr_lpa": "20", "expected_comp_text_international": "USD 60,000"},
    experience={"total_years_professional": 2.5, "years_java": "2.5", "years_typescript_react": "1"},
    education={"highest_degree": "B.Tech", "university": "Example University", "graduation_year": 2024},
    history={"employment_agreements_or_noncompete": "no", "previous_employers_extra": ["Side Client"]},
    sourcing={"how_did_you_hear": "Company careers page"},
    interview={"needs_accommodations": "no", "over_18": "yes"},
    contact={"linkedin_url": "https://www.linkedin.com/in/example"},
)


def ask(
    label: str,
    kind: FieldKind = FieldKind.TEXT,
    required: bool = True,
    options: list[str] | None = None,
    b: AnswerBank | None = FILLED,
    country: str | None = "IN",
    company: str | None = "Acme",
    matcher: Any = None,
) -> Any:
    f = FormField(key="#q", label=label, kind=kind, required=required, options=options or [])
    return map_field(f, PROFILE, country, TODAY, b, company, matcher)


# ------------------------------------------------------------------ loading


def test_template_loads_and_defaults_are_safe() -> None:
    b = load_answer_bank(TEMPLATE)
    assert b.get("compensation.current_ctc_inr_lpa") is None  # ASK_EACH_TIME
    assert b.get("declarations.privacy_notice_acknowledgement") is None
    assert b.get("sensitive.gender") == "Decline to self-identify"
    _filled, total, missing = b.coverage()
    assert total > 50 and "contact.linkedin_url" in missing


def test_yaml_booleans_and_numbers_become_text() -> None:
    assert FILLED.get("location.willing_to_relocate") == "yes"
    assert FILLED.get("experience.total_years_professional") == "2.5"
    assert FILLED.authorized("IN") == "yes" and FILLED.authorized("US") == "no"


def test_typos_and_bad_values_are_rejected() -> None:
    with pytest.raises(ValidationError):
        bank(contact={"linkdin_url": "x"})
    with pytest.raises(ValidationError):
        bank(work_authorization={"US": "maybe"})


# ------------------------------------------------------------------ deterministic matching


@pytest.mark.parametrize(
    ("label", "kind", "options", "value"),
    [
        ("When can you start?", FieldKind.TEXT, None, "30 days after offer"),
        ("Expected CTC (INR)", FieldKind.TEXT, None, "20"),
        ("How many years of experience do you have with Java?", FieldKind.TEXT, None, "2.5"),
        ("Years of JavaScript / TypeScript experience", FieldKind.TEXT, None, "1"),
        ("Total years of professional experience", FieldKind.NUMBER, None, "2.5"),
        ("Are you willing to relocate?", FieldKind.SELECT, ["Yes", "No"], "Yes"),
        ("Relocation preferences", FieldKind.TEXTAREA, None, "Open to relocating anywhere"),
        (
            "Are you subject to any employment agreements and/or post-employment restrictions with your current "
            "employer?",
            FieldKind.COMBOBOX,
            None,
            "No",
        ),
        ("How did you hear about this job?", FieldKind.TEXT, None, "Company careers page"),
        ("Are you currently location in either Canada, UK or Poland?", FieldKind.COMBOBOX, None, "No"),
        ("Have you previously worked at or consulted for Acme?", FieldKind.COMBOBOX, None, "No"),
        ("Have you previously worked for Side Client?", FieldKind.SELECT, ["Yes", "No"], "Yes"),
        ("University", FieldKind.TEXT, None, "Example University"),
        ("LinkedIn Profile", FieldKind.URL, None, "https://www.linkedin.com/in/example"),
        ("Do you require visa sponsorship?", FieldKind.SELECT, ["Yes", "No"], "No"),
    ],
)
def test_bank_answers(label: str, kind: FieldKind, options: list[str] | None, value: str) -> None:
    p = ask(label, kind, options=options)
    assert p.source in (AnswerSource.APPROVED_ANSWER, AnswerSource.PROFILE, AnswerSource.WORK_AUTH), p.rule
    assert p.value == value


def test_international_salary_uses_international_answer() -> None:
    assert ask("Salary expectation", country="US").value == "USD 60,000"


def test_ask_each_time_goes_to_owner() -> None:
    p = ask("Current CTC")
    assert p.source is AnswerSource.MISSING and p.rule.endswith(":ask")


def test_yes_no_question_never_gets_free_text() -> None:
    p = ask("Do you have a bachelor's degree?", FieldKind.SELECT, options=["Yes", "No"])
    assert p.source is AnswerSource.MISSING and "not_yes_no" in p.rule


def test_previous_employer_unknown_company_goes_to_owner() -> None:
    assert ask("Have you previously worked for us?", FieldKind.COMBOBOX, company=None).source is AnswerSource.MISSING


# ------------------------------------------------------------------ sensitive / declarations


def test_sensitive_decline_picks_the_forms_wording() -> None:
    p = ask(
        "Veteran Status",
        FieldKind.SELECT,
        required=False,
        options=["I am a protected veteran", "I am not a protected veteran", "I don't wish to answer"],
    )
    assert (p.source, p.value) == (AnswerSource.APPROVED_ANSWER, "I don't wish to answer")


def test_sensitive_without_owner_answer_is_manual() -> None:
    assert ask("Date of birth").source is AnswerSource.MANUAL_SENSITIVE
    assert ask("Gender", b=None, required=False).source is AnswerSource.MANUAL_SENSITIVE


def test_declarations_only_with_explicit_opt_in() -> None:
    label = "I have read and agree to the privacy notice"
    assert ask(label, FieldKind.CHECKBOX).source is AnswerSource.MANUAL_DECLARATION
    opted = bank(declarations={"privacy_notice_acknowledgement": "yes"})
    p = ask(label, FieldKind.CHECKBOX, b=opted)
    assert (p.source, p.value) == (AnswerSource.APPROVED_ANSWER, "Yes")


# ------------------------------------------------------------------ LLM key matcher


class FakeGateway:
    def __init__(self, key: str | None, confidence: float) -> None:
        self.key, self.confidence, self.calls = key, confidence, []

    def generate(self, **kw: Any) -> Any:
        from career_agent.browser.llm_match import KeyChoice

        self.calls.append(kw)

        class R:
            value = KeyChoice(key=self.key, confidence=self.confidence)

        return R()


def test_llm_maps_odd_wording_to_a_key_without_seeing_values() -> None:
    gw = FakeGateway("availability.earliest_start", 0.93)
    m = LlmKeyMatcher(gw, "model")  # type: ignore[arg-type]
    p = ask("What's your joining timeline if selected?", matcher=m)
    assert (p.source, p.value, p.rule) == (
        AnswerSource.APPROVED_ANSWER,
        "30 days after offer",
        "llm:availability.earliest_start",
    )
    sent = repr(gw.calls[0])
    assert "30 days after offer" not in sent and "Pune" not in sent and "B.Tech" not in sent
    ask("What's your joining timeline if selected?", matcher=m)
    assert m.calls == 1  # cached


@pytest.mark.parametrize(("key", "conf"), [("not.a.key", 0.99), ("availability.earliest_start", 0.5), (None, 0.9)])
def test_llm_unsure_or_invalid_goes_to_owner(key: str | None, conf: float) -> None:
    m = LlmKeyMatcher(FakeGateway(key, conf), "model")  # type: ignore[arg-type]
    assert ask("Something unusual?", matcher=m).source is AnswerSource.MISSING


def test_llm_never_used_for_sensitive_or_optional() -> None:
    gw = FakeGateway("availability.earliest_start", 0.99)
    m = LlmKeyMatcher(gw, "model")  # type: ignore[arg-type]
    ask("Date of birth", matcher=m)
    ask("Anything else you'd like to share?", required=False, matcher=m)
    assert gw.calls == []


def test_llm_matcher_itself_refuses_sensitive_and_declarations() -> None:
    gw = FakeGateway("availability.earliest_start", 0.99)
    m = LlmKeyMatcher(gw, "model")  # type: ignore[arg-type]
    for label in ("What is your gender?", "I certify that all information is accurate"):
        assert m(FormField(key="#q", label=label, kind=FieldKind.TEXT, required=True)) is None
    assert gw.calls == []


def test_previously_worked_here_is_yes_for_a_past_employer() -> None:
    past = PROFILE.roles[-1].employer
    p = ask("Have you previously worked for us?", FieldKind.SELECT, options=["Yes", "No"], company=past)
    assert (p.source, p.value) == (AnswerSource.APPROVED_ANSWER, "Yes")


def test_password_fields_are_never_filled_even_with_a_matching_saved_answer() -> None:
    risky = PROFILE.model_copy(update={"approved_answers": {"Password": "should-never-be-typed"}})
    f = FormField(key="#pw", label="Password", kind=FieldKind.PASSWORD, required=True)
    p = map_field(f, risky, "IN", TODAY, FILLED)
    assert p.source is AnswerSource.MISSING and p.value is None
