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
    years_evidence: str | None = None  # the sentence the requirement came from (audit)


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
    found = _years_with_evidence(text)
    return found[0] if found else None


def _years_with_evidence(text: str) -> tuple[float, str] | None:
    best: tuple[float, str] | None = None
    for m in _YEARS.finditer(text):
        window = text[max(0, m.start() - 80) : m.end() + 80]
        if not _YEARS_CONTEXT.search(window):
            continue
        low = float(m.group(1))
        if low > 20:  # ignore "30 years in business"-style company facts
            continue
        if best is None or low < best[0]:
            start = max(text.rfind(".", 0, m.start()), text.rfind("\n", 0, m.start())) + 1
            end_dot = text.find(".", m.end())
            end_nl = text.find("\n", m.end())
            ends = [e for e in (end_dot, end_nl) if e != -1]
            end = min(ends) if ends else len(text)
            best = (low, " ".join(text[start:end].split())[:200])
    return best


def prefilter(job: Job, company: Company, profile: CandidateProfile, today: date) -> PrefilterResult:
    prefs = profile.preferences
    title = job.title.lower()
    title_for_exclusion = title.replace("member of technical staff", "mts")
    text = f"{job.title}\n{job.description_text}"
    skip: list[str] = []
    review: list[str] = []

    if company.company_id in prefs.excluded_company_ids:
        skip.append("excluded_company")
    if not job.is_open:
        skip.append("job_closed")

    excluded = [w for w, p in _terms(prefs.role_keywords_exclude) if p.search(title_for_exclusion)]
    if excluded:
        skip.append("title_excluded:" + ",".join(excluded))
    elif not any(p.search(title) for _, p in _terms(prefs.role_keywords_include)):
        skip.append("title_not_target_role")

    found = _years_with_evidence(text)
    req, years_evidence = found if found else (None, None)
    have_years = profile.full_time_months(today) / 12
    if req is not None:
        if req > prefs.max_required_years:
            skip.append(f"requires_{req:g}_years")
        elif req >= prefs.review_required_years or req > have_years + 1.5:
            review.append(f"requires_{req:g}_years_vs_{have_years:.1f}")
    elif _SENIOR.search(title):
        review.append("senior_title_no_stated_years")

    location_ok, remote_restricted = _location_check(job, profile)
    remote_restricted = remote_restricted or (job.workplace == "REMOTE" and bool(_REMOTE_RESTRICT.search(text)))
    auth_required = bool(_AUTH.search(text))
    foreign_no = profile.work_authorization.other_countries == "no"
    if remote_restricted:
        if foreign_no:
            skip.append("remote_requires_local_work_authorization")
        else:
            review.append("remote_region_restricted")
    elif location_ok is False:
        if foreign_no and auth_required:
            skip.append("no_sponsorship_offered")
        elif foreign_no:
            review.append("visa_sponsorship_needed")
        else:
            review.append("location_outside_preferences")
    elif auth_required and location_ok is not True:
        # unknown location + an authorization requirement: owner must check which country
        review.append("work_authorization_mentioned")

    if prefs.min_compensation_inr_lpa is not None:
        top = _max_inr_lpa(text)
        if top is not None and top < prefs.min_compensation_inr_lpa:
            skip.append(f"compensation_below_min:{top:g}_lpa")

    if job.official_url is None:
        review.append("official_url_unverified")

    if skip:
        return PrefilterResult(Gate.SKIP, tuple(skip + review), req, location_ok, years_evidence=years_evidence)
    if review:
        return PrefilterResult(Gate.REVIEW, tuple(review), req, location_ok, years_evidence=years_evidence)
    return PrefilterResult(Gate.PASS, (), req, location_ok, years_evidence=years_evidence)


_LOC_PLACEHOLDER = re.compile(r"^\s*(n/?a|na|tbd|tba|none|-+|\?+)?\s*$", re.I)
_GLOBAL_REMOTE = re.compile(r"^(remote|anywhere|worldwide|global|remote[\s,-]*(worldwide|global|anywhere))$", re.I)


def _location_check(job: Job, profile: CandidateProfile) -> tuple[bool | None, bool]:
    """Returns (location_ok, remote_region_restricted)."""
    prefs = profile.preferences
    locations = [loc for loc in job.locations if not _LOC_PLACEHOLDER.match(loc)]
    india_terms = [c.lower() for c in prefs.locations_ok] + ["india"]
    blob = " ".join(locations).lower()
    in_india = any(t in blob for t in india_terms)
    is_remote = job.workplace == "REMOTE" or "remote" in blob

    if is_remote and prefs.remote_ok:
        parts = [p.strip() for loc in locations for p in re.split(r"[;,|/]| - ", loc) if p.strip()]
        foreign_only = parts and not in_india and not all(_GLOBAL_REMOTE.match(p) for p in parts)
        if foreign_only:
            return False, True  # e.g. "Remote - USA", "Remote, Poland": hires only where authorized
        return True, False
    if not locations:
        return None, False
    if in_india:
        return True, False
    return False, False


def _max_inr_lpa(text: str) -> float | None:
    values = []
    for m in _INR.finditer(text):
        values.append(float(m.group(2) or m.group(1)))
    return max(values) if values else None


# Review reasons the model can help with (fit judgement), vs. ones only the owner can resolve.
MODEL_RESOLVABLE_REVIEW = (
    "senior_title_no_stated_years",
    "requires_",
    "official_url_unverified",
    "visa_sponsorship_needed",  # owner is open to relocation with sponsorship; fit is still worth knowing
)
STRIKES = ("requires_", "senior_title_no_stated_years", "visa_sponsorship_needed")
OWNER_ONLY_REVIEW = ("remote_region_restricted", "location_outside_preferences", "work_authorization_mentioned")


def worth_matching(result: PrefilterResult, profile: CandidateProfile) -> bool:
    """Spend model tokens only where the answer can change a decision.

    PASS -> yes. REVIEW -> only if every reason is a fit question; location / work-authorization
    reviews wait for the owner (or for profile.work_authorization to be filled in).
    """
    if result.gate is Gate.PASS:
        return True
    if result.gate is Gate.SKIP:
        return False
    owner_only = [r for r in result.reasons if r.startswith(OWNER_ONLY_REVIEW)]
    if owner_only and not profile.work_authorization.known():
        return False
    # Two independent strikes (e.g. needs a visa AND 5+ years / senior) cannot reach a good tier:
    # live run 2026-12-13 spent 15/20 calls on such jobs, all ending SKIP.
    strikes = sum(1 for r in result.reasons if r.startswith(STRIKES))
    if strikes >= 2:
        return False
    return all(r.startswith(MODEL_RESOLVABLE_REVIEW + OWNER_ONLY_REVIEW) for r in result.reasons)
