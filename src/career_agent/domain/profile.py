"""Versioned candidate profile (charter §8).

Only owner-supplied facts. Every claim used in matching or resumes must cite a
fact_id from here. Legal / demographic / immigration answers are NEVER inferred:
anything not explicitly set stays None and routes to manual review.
The real profile lives in git-ignored config/private/; the repo holds an example.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

FactKind = Literal["employment", "achievement", "project", "education", "skill", "award", "internship"]
_YM = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Identity(Strict):
    full_name: str
    email: str
    phone: str | None = None
    city: str
    country: str
    links: dict[str, str] = Field(default_factory=dict)  # label -> URL


class Role(Strict):
    """An employment or internship; its bullet facts reference it via parent."""

    fact_id: str
    kind: Literal["employment", "internship"]
    employer: str
    title: str
    location: str | None = None
    start: str  # YYYY-MM
    end: str | None = None  # None = present

    @model_validator(mode="after")
    def _dates(self) -> Role:
        for v in (self.start, self.end):
            if v is not None and not _YM.match(v):
                raise ValueError(f"{self.fact_id}: dates must be YYYY-MM")
        if self.end and self.end < self.start:
            raise ValueError(f"{self.fact_id}: end before start")
        return self


class Fact(Strict):
    fact_id: str
    kind: FactKind
    text: str  # verbatim or near-verbatim owner wording
    parent: str | None = None  # Role.fact_id for achievements
    skills: list[str] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=list)  # literal numbers that must not change, e.g. "€200K"


class Preferences(Strict):
    target_roles: list[str]
    role_keywords_include: list[str]
    role_keywords_exclude: list[str]
    locations_ok: list[str]  # cities acceptable for onsite/hybrid
    remote_ok: bool = True
    relocation_ok: bool = True
    open_to_international: bool = True
    notice_period_days: int = Field(ge=0)
    min_compensation_inr_lpa: float | None = None
    excluded_company_ids: list[str] = Field(default_factory=list)
    max_required_years: float = 5.0  # postings demanding more than this are skipped
    review_required_years: float = 4.0  # between review and max -> human review


class WorkAuthorization(Strict):
    """Per jurisdiction: 'yes' | 'no' | None (unknown -> manual). Never inferred.

    other_countries applies to every country not listed in by_country; None means unknown.
    """

    by_country: dict[str, Literal["yes", "no"] | None] = Field(default_factory=dict)
    other_countries: Literal["yes", "no"] | None = None

    def known(self) -> bool:
        return bool(self.by_country) or self.other_countries is not None


class CandidateProfile(Strict):
    profile_version: int = Field(ge=1)
    candidate_id: str
    identity: Identity
    roles: list[Role]
    facts: list[Fact]
    skills: dict[str, list[str]]  # category -> skills (owner-stated)
    preferences: Preferences
    work_authorization: WorkAuthorization = WorkAuthorization()
    approved_answers: dict[str, str] = Field(default_factory=dict)  # question key -> owner-approved answer

    @model_validator(mode="after")
    def _ids(self) -> CandidateProfile:
        ids = [r.fact_id for r in self.roles] + [f.fact_id for f in self.facts]
        dupes = {i for i in ids if ids.count(i) > 1}
        if dupes:
            raise ValueError(f"duplicate fact ids: {sorted(dupes)}")
        role_ids = {r.fact_id for r in self.roles}
        for f in self.facts:
            if f.parent and f.parent not in role_ids:
                raise ValueError(f"{f.fact_id}: unknown parent {f.parent}")
        return self

    # -------- derived, deterministic --------

    def skill_ids(self) -> dict[str, list[str]]:
        """Owner-stated skill groups as citable ids, e.g. S.backend."""
        return {f"S.{cat}": items for cat, items in self.skills.items()}

    def fact_ids(self) -> set[str]:
        return {r.fact_id for r in self.roles} | {f.fact_id for f in self.facts} | set(self.skill_ids())

    def full_time_months(self, today: date) -> int:
        """Months of full-time employment (internships excluded). Never inferred from keywords."""
        total = 0
        for r in self.roles:
            if r.kind != "employment":
                continue
            sy, sm = map(int, r.start.split("-"))
            ey, em = (today.year, today.month) if r.end is None else map(int, r.end.split("-"))
            total += max(0, (ey - sy) * 12 + (em - sm))
        return total

    def digest(self) -> str:
        """Stable hash of the profile content (for match caching and approval binding)."""
        payload = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode()).hexdigest()

    def facts_for_model(self) -> str:
        """Facts rendered for an LLM prompt: ids + text, NO contact details."""
        lines = []
        for r in self.roles:
            end = r.end or "present"
            lines.append(f"{r.fact_id}: [{r.kind}] {r.title} at {r.employer} ({r.start} to {end})")
        for f in self.facts:
            parent = f" (under {f.parent})" if f.parent else ""
            lines.append(f"{f.fact_id}: [{f.kind}]{parent} {f.text}")
        for sid, items in self.skill_ids().items():
            lines.append(f"{sid}: [skills] {', '.join(items)}")
        return "\n".join(lines)


def load_profile(path: Path) -> CandidateProfile:
    return CandidateProfile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
