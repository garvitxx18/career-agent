"""Deterministic hard filters before any model call (charter §8).

PASS   -> eligible for LLM matching
REVIEW -> plausible, but something needs the owner (unknown requirement, work authorization, seniority)
SKIP   -> clearly out of scope; no LLM tokens spent

Years of experience are compared against the profile's *computed* full-time months,
never inferred from keyword mentions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum

from career_agent.domain.models import Company, Job
from career_agent.domain.profile import CandidateProfile


class Gate(StrEnum):
    PASS = "PASS"  # noqa: S105 - gate name, not a credential
    REVIEW = "REVIEW"
    SKIP = "SKIP"


@dataclass(frozen=True)
class PrefilterResult:
    gate: Gate
    reasons: tuple[str, ...] = ()
    required_years_min: float | None = None
    location_ok: bool | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)


_YEARS = re.compile(
    r"(?<![\d.])(\d{1,2}(?:\.\d)?)\s*(?:\+|plus)?\s*(?:(?:-|\u2013|\u2014|to)\s*(\d{1,2})\s*)?\+?\s*(?:years?|yrs?)\b",
    re.I,
)
_YEARS_CONTEXT = re.compile(r"experience|exp\b|background|track record|working|building|developing|industry", re.I)
# Real work-authorization requirements only. EEO boilerplate ("without regard to ... citizenship")
# must not match (it appeared in ~40% of live postings on 2026-12-13).
_AUTH = re.compile(
    r"(authori[sz]ed to work in|legally (?:authori[sz]ed|eligible) to work|right to work in|"
    r"(?:not|unable to|cannot|won't|will not|do not|does not) (?:provide |offer )?(?:visa )?sponsor|"
    r"(?:require|need)s? (?:visa )?sponsorship|without (?:the need for )?(?:visa )?sponsorship|"
    r"work permit (?:is )?required|must (?:hold|have) (?:a )?(?:valid )?(?:work permit|work visa)|"
    r"security clearance)",
    re.I,
)
_REMOTE_RESTRICT = re.compile(
    r"(remote[^.\n]{0,40}(?:us|united states|usa|canada|uk|united kingdom|europe|eu|emea|latam|americas)\b|"
    r"(?:must|need to|required to) (?:be )?(?:located|based|reside) in)",
    re.I,
)
_INR = re.compile(
    r"(?:₹|inr|rs\.?)\s*(\d{1,3}(?:\.\d+)?)\s*(?:-|\u2013|to)?\s*(\d{1,3}(?:\.\d+)?)?\s*(?:lpa|lakhs?|l\b)", re.I
)
_SENIOR = re.compile(r"\b(senior|sr\.?|lead)\b", re.I)


def _terms(words: list[str]) -> list[tuple[str, re.Pattern[str]]]:
    return [(w.strip().lower(), re.compile(rf"\b{re.escape(w.strip().lower())}\b")) for w in words if w.strip()]


def required_years(text: str) -> float | None:
    """Smallest experience lower-bound stated near experience wording, if any."""
    found: list[float] = []
    for m in _YEARS.finditer(text):
        window = text[max(0, m.start() - 80) : m.end() + 80]
        if not _YEARS_CONTEXT.search(window):
            continue
        low = float(m.group(1))
        if low <= 20:  # ignore "30 years in business"-style company facts
            found.append(low)
    return min(found) if found else None


def prefilter(job: Job, company: Company, profile: CandidateProfile, today: date) -> PrefilterResult:
    prefs = profile.preferences
    title = job.title.lower()
    text = f"{job.title}\n{job.description_text}"
    skip: list[str] = []
    review: list[str] = []

    if company.company_id in prefs.excluded_company_ids:
        skip.append("excluded_company")
    if not job.is_open:
        skip.append("job_closed")

    excluded = [w for w, p in _terms(prefs.role_keywords_exclude) if p.search(title)]
    if excluded:
        skip.append("title_excluded:" + ",".join(excluded))
    elif not any(p.search(title) for _, p in _terms(prefs.role_keywords_include)):
        skip.append("title_not_target_role")

    req = required_years(text)
    have_years = profile.full_time_months(today) / 12
    if req is not None:
        if req > prefs.max_required_years:
            skip.append(f"requires_{req:g}_years")
        elif req >= prefs.review_required_years or req > have_years + 1.5:
            review.append(f"requires_{req:g}_years_vs_{have_years:.1f}")
    elif _SENIOR.search(title):
        review.append("senior_title_no_stated_years")

    location_ok = _location_ok(job, profile)
    if location_ok is False:
        review.append("location_outside_preferences")
    if job.workplace == "REMOTE" and _REMOTE_RESTRICT.search(text):
        review.append("remote_region_restricted")
    if _AUTH.search(text):
        review.append("work_authorization_mentioned")

    if prefs.min_compensation_inr_lpa is not None:
        top = _max_inr_lpa(text)
        if top is not None and top < prefs.min_compensation_inr_lpa:
            skip.append(f"compensation_below_min:{top:g}_lpa")

    if job.official_url is None:
        review.append("official_url_unverified")

    if skip:
        return PrefilterResult(Gate.SKIP, tuple(skip + review), req, location_ok)
    if review:
        return PrefilterResult(Gate.REVIEW, tuple(review), req, location_ok)
    return PrefilterResult(Gate.PASS, (), req, location_ok)


def _location_ok(job: Job, profile: CandidateProfile) -> bool | None:
    prefs = profile.preferences
    if job.workplace == "REMOTE" and prefs.remote_ok:
        return True
    if not job.locations:
        return None
    blob = " ".join(job.locations).lower()
    if "remote" in blob and prefs.remote_ok:
        return True
    if any(city.lower() in blob for city in prefs.locations_ok):
        return True
    return False


def _max_inr_lpa(text: str) -> float | None:
    values = []
    for m in _INR.finditer(text):
        values.append(float(m.group(2) or m.group(1)))
    return max(values) if values else None
