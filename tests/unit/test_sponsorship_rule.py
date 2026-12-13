"""Owner rule (2026-12-14): any job outside India -> "Yes, I will require sponsorship"; India -> "No"."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from career_agent.browser.mapping import AnswerSource, map_field
from career_agent.browser.schema import FieldKind, FormField
from career_agent.domain.geo import countries_from_locations
from career_agent.domain.profile import load_profile

ROOT = Path(__file__).resolve().parents[2]
BASE = load_profile(ROOT / "tests" / "fixtures" / "profile_example.yaml")
OWNER = BASE.model_copy(
    update={
        "work_authorization": BASE.work_authorization.model_copy(
            update={"by_country": {"IN": "yes"}, "other_countries": "no"}
        )
    }
)
LABEL = "Will you now or in the future require sponsorship for a visa to remain in your current location?"


def answer(country: str | None, kind: FieldKind = FieldKind.COMBOBOX, label: str = LABEL) -> tuple[AnswerSource, str]:
    f = FormField(
        key="#q", label=label, kind=kind, required=True, options=["Yes", "No"] if kind is FieldKind.SELECT else []
    )
    p = map_field(f, OWNER, country, date(2026, 12, 14))
    return p.source, p.value or p.rule


@pytest.mark.parametrize("country", ["CA", "GB", "PL", "US", "DE", "SG", "AE", "CA,GB,PL"])
def test_outside_india_requires_sponsorship(country: str) -> None:
    assert answer(country) == (AnswerSource.WORK_AUTH, "Yes")
    assert answer(country, FieldKind.SELECT) == (AnswerSource.WORK_AUTH, "Yes")


def test_india_does_not() -> None:
    assert answer("IN") == (AnswerSource.WORK_AUTH, "No")


def test_authorized_to_work_is_the_mirror() -> None:
    label = "Are you legally authorized to work in the country where this job is located?"
    assert answer("CA", label=label) == (AnswerSource.WORK_AUTH, "No")
    assert answer("IN", label=label) == (AnswerSource.WORK_AUTH, "Yes")


@pytest.mark.parametrize(("country", "rule"), [(None, "work_auth_unknown"), ("IN,US", "work_auth_mixed")])
def test_unknown_or_mixed_goes_to_owner(country: str | None, rule: str) -> None:
    assert answer(country) == (AnswerSource.MISSING, rule)


@pytest.mark.parametrize(
    ("locations", "codes"),
    [
        (["Remote, Canada", "Remote, Poland", "Remote, United Kingdom"], {"CA", "PL", "GB"}),
        (["Bangalore, India"], {"IN"}),
        (["Remote - India"], {"IN"}),
        (["Remote"], set()),
        (["EMEA"], set()),
        (["Bengaluru", "London"], {"IN", "GB"}),
    ],
)
def test_countries_from_locations(locations: list[str], codes: set[str]) -> None:
    assert countries_from_locations(locations) == codes
