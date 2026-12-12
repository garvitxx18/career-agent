"""Match evaluation (charter §8, ADR-0006/0007).

The model rates five categories and must cite candidate fact ids. The final score is
computed here, deterministically, with the charter weights:
    technical 40, experience 25, role relevance 20, location/preferences 10, domain 5.
Uncited ratings are clamped; unknown fact ids are dropped and flagged; experience and
location come from deterministic data when available. Scores are NOT interview probability.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, Field

from career_agent.agents.llm import LLMGateway
from career_agent.domain.models import Company, Job, utcnow
from career_agent.domain.profile import CandidateProfile
from career_agent.matching.prefilter import Gate, PrefilterResult, prefilter
from career_agent.persistence.base import DocumentStore

MATCHES = "match_results"
PROMPT_VERSION = "match-v3"
WEIGHTS = {"technical": 40, "experience": 25, "role_relevance": 20, "location": 10, "domain": 5}
UNCITED_CAP = 50
# Context the model may cite alongside profile facts (live: it cited these keys as fact ids).
CONTEXT_IDS = frozenset({"CTX.experience", "CTX.location"})


class Tier(StrEnum):
    PRIORITY = "PRIORITY"  # >= 85
    STANDARD = "STANDARD"  # 75-84
    REVIEW = "REVIEW"  # 65-74, or any gate/requirement concern
    SKIP = "SKIP"  # < 65 or prefilter SKIP


# ---------- model output schema (untrusted until validated) ----------


def _trim(n: int) -> BeforeValidator:
    """Models don't reliably honour length limits; trim instead of discarding a whole answer."""

    def f(v: Any) -> Any:
        return v[:n] if isinstance(v, str | list) else v

    return BeforeValidator(f)


class CategoryRating(BaseModel):
    rating: int = Field(ge=0, le=100)
    evidence_fact_ids: Annotated[list[str], _trim(12)]
    rationale: Annotated[str, _trim(400)]


class Requirement(BaseModel):
    requirement: Annotated[str, _trim(200)]
    must_have: bool
    status: Literal["met", "partially_met", "not_met", "unknown"]
    evidence_fact_ids: Annotated[list[str], _trim(8)]


class MatchAssessment(BaseModel):
    technical: CategoryRating
    experience: CategoryRating
    role_relevance: CategoryRating
    domain: CategoryRating
    requirements: Annotated[list[Requirement], _trim(15)]
    uncertainty: Literal["low", "medium", "high"]


INSTRUCTIONS = (
    "Assess how well the candidate fits the job using ONLY the candidate facts provided (cite their ids). "
    "Rate 0-100 for: technical (required skills/stack), experience (depth and level vs what is asked), "
    "role_relevance (kind of work), domain (industry/problem domain). "
    "List the job's key verifiable requirements (max 15): technologies, years, domain knowledge, degrees, "
    "location or work-authorization constraints. Do NOT list soft skills (communication, teamwork, ownership, "
    "curiosity): they cannot be verified from facts. Mark must_have when the posting says required/must, and set "
    "status met/partially_met/not_met/unknown with supporting fact ids. Never invent facts, years, or skills; "
    "if the facts do not show something, the status is not_met or unknown. Be calibrated, not generous."
)


@dataclass(frozen=True)
class MatchResult:
    job_id: str
    score: float | None
    tier: Tier
    categories: dict[str, int]
    reasons: tuple[str, ...]
    flags: tuple[str, ...]
    gate: Gate
    model: str | None
    prompt_version: str
    profile_digest: str
    est_cost_usd: float | None
    assessment: MatchAssessment | None


def tier_for(score: float) -> Tier:
    if score >= 85:
        return Tier.PRIORITY
    if score >= 75:
        return Tier.STANDARD
    if score >= 65:
        return Tier.REVIEW
    return Tier.SKIP


def experience_rating(required_years: float | None, have_years: float) -> int | None:
    if required_years is None:
        return None
    if have_years >= required_years:
        return 100
    return max(0, round(100 - 30 * (required_years - have_years)))


def score_assessment(
    a: MatchAssessment, gate: PrefilterResult, profile: CandidateProfile, today: date
) -> tuple[float, dict[str, int], list[str]]:
    """Deterministic scoring + validation of model output. Returns (score, categories, flags)."""
    valid_ids = profile.fact_ids() | CONTEXT_IDS
    flags: list[str] = []
    cats: dict[str, int] = {}

    for name in ("technical", "experience", "role_relevance", "domain"):
        c: CategoryRating = getattr(a, name)
        cited = [f for f in c.evidence_fact_ids if f in valid_ids]
        bogus = [f for f in c.evidence_fact_ids if f not in valid_ids]
        if bogus:
            flags.append(f"{name}:unknown_fact_ids:{','.join(bogus[:5])}")
        rating = c.rating
        if not cited and rating > UNCITED_CAP:
            flags.append(f"{name}:uncited_rating_clamped")
            rating = UNCITED_CAP
        cats[name] = rating

    det_exp = experience_rating(gate.required_years_min, profile.full_time_months(today) / 12)
    if det_exp is not None:
        if det_exp < cats["experience"]:
            flags.append("experience:clamped_to_stated_years")
        cats["experience"] = min(cats["experience"], det_exp)
    else:
        cats["experience"] = min(cats["experience"], 80)  # no stated requirement: never assume a perfect fit

    cats["location"] = {True: 100, None: 70, False: 40}[gate.location_ok]

    for r in a.requirements:
        bogus = [f for f in r.evidence_fact_ids if f not in valid_ids]
        if bogus:
            flags.append(f"requirement:unknown_fact_ids:{','.join(bogus[:5])}")
        if r.must_have and r.status == "not_met":
            flags.append(f"must_have_not_met:{r.requirement[:80]}")
        if r.must_have and r.status == "unknown":
            flags.append(f"must_have_unknown:{r.requirement[:80]}")

    score = sum(cats[k] * w for k, w in WEIGHTS.items()) / 100
    return round(score, 1), cats, flags


class MatchService:
    def __init__(
        self,
        gateway: LLMGateway,
        store: DocumentStore,
        profile: CandidateProfile,
        model: str = "gemini-3.5-flash-lite",
        today: Callable[[], date] = lambda: utcnow().date(),
    ) -> None:
        self._gw = gateway
        self._store = store
        self._profile = profile
        self._model = model
        self._today = today

    def _location_context(self) -> str:
        p, wa = self._profile, self._profile.work_authorization
        auth = ", ".join(f"{c}: {v}" for c, v in wa.by_country.items()) or "unknown"
        other = {"yes": "authorized", "no": "needs visa sponsorship", None: "unknown"}[wa.other_countries]
        return (
            f"Based in {p.identity.city}, {p.identity.country}. Work authorization: {auth}; other countries: {other}. "
            f"Open to remote: {p.preferences.remote_ok}; relocation: {p.preferences.relocation_ok}. "
            "Use this for location/work-authorization requirements (status met/not_met, not unknown)."
        )

    def cache_key(self, job: Job) -> str:
        raw = f"{job.job_id}|{job.content_hash}|{self._profile.digest()}|{PROMPT_VERSION}|{self._model}"
        return "match_" + hashlib.sha256(raw.encode()).hexdigest()[:40]

    def evaluate(self, job: Job, company: Company) -> MatchResult:
        today = self._today()
        gate = prefilter(job, company, self._profile, today)
        digest = self._profile.digest()
        if gate.gate is Gate.SKIP:
            return MatchResult(
                job.job_id, None, Tier.SKIP, {}, gate.reasons, (), gate.gate, None, PROMPT_VERSION, digest, 0.0, None
            )

        key = self.cache_key(job)
        cached = self._store.get(MATCHES, key)
        if cached is not None:
            return _from_doc(cached)

        res = self._gw.generate(
            task="match",
            model=self._model,
            instructions=INSTRUCTIONS,
            trusted={
                "candidate_facts": self._profile.facts_for_model(),
                "candidate_context": (
                    f"CTX.experience: {self._profile.full_time_months(today) / 12:.1f} years full-time "
                    "(computed from employment dates; internships excluded)\n"
                    f"CTX.location: {self._location_context()}"
                ),
            },
            untrusted={
                "job_posting": f"Title: {job.title}\nLocations: {', '.join(job.locations)}\n\n{job.description_text}"
            },
            schema=MatchAssessment,
            max_output_tokens=2048,
        )
        score, cats, flags = score_assessment(res.value, gate, self._profile, today)
        tier = tier_for(score)
        concerns = gate.gate is Gate.REVIEW or any(f.startswith("must_have_") for f in flags)
        if concerns and tier in (Tier.PRIORITY, Tier.STANDARD):
            tier = Tier.REVIEW
        result = MatchResult(
            job.job_id,
            score,
            tier,
            cats,
            gate.reasons,
            tuple(flags),
            gate.gate,
            self._model,
            PROMPT_VERSION,
            digest,
            res.usage.cost_usd(),
            res.value,
        )
        self._store.run_transaction(lambda tx: tx.set(MATCHES, key, _to_doc(result)))
        return result


class _Record(BaseModel):
    job_id: str
    score: float | None
    tier: Tier
    categories: dict[str, int]
    reasons: list[str]
    flags: list[str]
    gate: Gate
    model: str | None
    prompt_version: str
    profile_digest: str
    est_cost_usd: float | None
    assessment: MatchAssessment | None


def _to_doc(r: MatchResult) -> dict[str, object]:
    rec = _Record(
        job_id=r.job_id,
        score=r.score,
        tier=r.tier,
        categories=r.categories,
        reasons=list(r.reasons),
        flags=list(r.flags),
        gate=r.gate,
        model=r.model,
        prompt_version=r.prompt_version,
        profile_digest=r.profile_digest,
        est_cost_usd=r.est_cost_usd,
        assessment=r.assessment,
    )
    return rec.model_dump(mode="json")


def _from_doc(d: dict[str, object]) -> MatchResult:
    rec = _Record.model_validate(d)
    return MatchResult(
        job_id=rec.job_id,
        score=rec.score,
        tier=rec.tier,
        categories=rec.categories,
        reasons=tuple(rec.reasons),
        flags=tuple(rec.flags),
        gate=rec.gate,
        model=rec.model,
        prompt_version=rec.prompt_version,
        profile_digest=rec.profile_digest,
        est_cost_usd=rec.est_cost_usd,
        assessment=rec.assessment,
    )
