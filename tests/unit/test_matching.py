from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from career_agent.agents.llm import FakeBackend, LLMGateway
from career_agent.domain.ids import content_hash
from career_agent.domain.models import Job
from career_agent.domain.profile import CandidateProfile, load_profile
from career_agent.matching.match import (
    MATCHES,
    MatchAssessment,
    MatchService,
    Tier,
    experience_rating,
    score_assessment,
    tier_for,
)
from career_agent.matching.prefilter import Gate, PrefilterResult, prefilter, required_years
from career_agent.persistence.memory import InMemoryStore
from tests.discovery_helpers import company

PROFILE = load_profile(Path(__file__).parents[1] / "fixtures" / "profile_example.yaml")
TODAY = date(2026, 12, 13)
NOW = datetime(2026, 12, 13, 6, tzinfo=UTC)


def job(
    title="Backend Engineer II",
    desc="Java, Spring Boot, Kafka. 2+ years of experience.",
    locs=("Bengaluru",),
    workplace="ONSITE",
    url="https://job-boards.greenhouse.io/acmegh/jobs/1",
    is_open=True,
    jid="job_1",
):
    return Job(
        job_id=jid,
        company_id="acme",
        canonical_key="req:1",
        title=title,
        locations=list(locs),
        workplace=workplace,
        official_url=url,
        description_text=desc,
        content_hash=content_hash(title + desc),
        fingerprint="f",
        first_seen_at=NOW,
        last_seen_at=NOW,
        is_open=is_open,
    )


# ---------------- profile ----------------


def test_profile_computes_experience_from_dates_only():
    assert PROFILE.full_time_months(TODAY) == 30  # internship months excluded
    assert "E1.1" in PROFILE.fact_ids() and "candidate@example.com" not in PROFILE.facts_for_model()


def test_profile_rejects_bad_data():
    raw = PROFILE.model_dump()
    raw["facts"] = [*raw["facts"], {**raw["facts"][0]}]
    with pytest.raises(ValueError, match="duplicate"):
        CandidateProfile.model_validate(raw)
    raw = PROFILE.model_dump()
    raw["roles"][0]["start"] = "2024-13"
    with pytest.raises(ValueError):
        CandidateProfile.model_validate(raw)


def test_work_authorization_is_never_defaulted():
    assert PROFILE.work_authorization.by_country == {}


# ---------------- years extraction ----------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("3+ years of experience in Java", 3),
        ("5-7 years experience building systems", 5),
        ("Software Engineer (8-12 years)", None),  # title-only bracket has no experience wording nearby
        ("At least 2 yrs of hands-on experience", 2),
        ("We have been in business for 30 years. 4+ years of experience required", 4),
        ("No experience requirement stated", None),
        ("Minimum 3 years of relevant professional experience; 6+ years preferred", 3),
    ],
)
def test_required_years(text, expected):
    assert required_years(text) == expected


# ---------------- prefilter gates ----------------


def gate(j, c=None):
    return prefilter(j, c or company(), PROFILE, TODAY)


def test_good_job_passes():
    r = gate(job())
    assert r.gate is Gate.PASS and r.required_years_min == 2 and r.location_ok is True


@pytest.mark.parametrize(
    "title,reason",
    [
        ("Engineering Manager, Payments", "title_excluded:manager"),
        ("Backend Engineering Intern", "title_excluded:intern"),
        ("Account Executive, India", "title_excluded:account executive"),
        ("Principal Software Engineer", "title_excluded:principal"),
        ("Product Designer", "title_not_target_role"),
    ],
)
def test_title_gates(title, reason):
    r = gate(job(title=title))
    assert r.gate is Gate.SKIP and reason in r.reasons


def test_member_of_technical_staff_not_caught_by_staff_exclusion():
    assert gate(job(title="Member of Technical Staff")).gate is Gate.PASS


def test_experience_gates():
    assert gate(job(desc="8+ years of experience")).gate is Gate.SKIP
    r = gate(job(desc="4.5 years of experience in backend"))
    assert r.gate is Gate.REVIEW
    assert gate(job(title="Senior Backend Engineer", desc="Java")).reasons == ("senior_title_no_stated_years",)


def test_location_and_authorization_reviews():
    assert gate(job(locs=("Berlin, Germany",))).reasons == ("location_outside_preferences",)
    assert gate(job(locs=("Remote",), workplace="REMOTE")).gate is Gate.PASS
    r = gate(job(locs=("Remote",), workplace="REMOTE", desc="Remote - US only. 2 years of experience"))
    assert "remote_region_restricted" in r.reasons
    r = gate(job(locs=(), desc="Must be authorized to work in the United States. 2 years of experience"))
    assert "work_authorization_mentioned" in r.reasons


@pytest.mark.parametrize(
    "text",
    [
        "We are an equal opportunity employer and do not discriminate on the basis of race, citizenship or age.",
        "Visa and Mastercard payments experience is a plus.",
        "Benefits include relocation and visa support for successful candidates.",
    ],
)
def test_eeo_boilerplate_is_not_a_work_authorization_requirement(text):
    assert "work_authorization_mentioned" not in gate(job(desc=f"Java. 2 years of experience. {text}")).reasons


@pytest.mark.parametrize(
    "text",
    [
        "Candidates must be legally authorized to work in Canada.",
        "We are unable to sponsor visas for this role.",
        "This role does not offer visa sponsorship.",
        "Applicants must have the right to work in the UK.",
    ],
)
def test_real_work_authorization_requirements_are_flagged(text):
    r = gate(job(locs=(), desc=f"Java. 2 years of experience. {text}"))
    assert "work_authorization_mentioned" in r.reasons


def test_compensation_and_exclusions():
    assert gate(job(desc="CTC ₹12-15 LPA. 2 years of experience")).gate is Gate.SKIP
    assert gate(job(desc="CTC ₹25-35 LPA. 2 years of experience")).gate is Gate.PASS
    assert gate(job(), company("excluded-co")).reasons[0] == "excluded_company"
    assert gate(job(is_open=False)).gate is Gate.SKIP
    assert "official_url_unverified" in gate(job(url=None)).reasons


# ---------------- deterministic scoring ----------------


def assessment(tech=90, exp=90, role=90, dom=70, ids=("E1.1",), reqs=None, uncertainty="low"):
    cat = lambda r: {"rating": r, "evidence_fact_ids": list(ids), "rationale": "x"}  # noqa: E731
    return MatchAssessment.model_validate(
        {
            "technical": cat(tech),
            "experience": cat(exp),
            "role_relevance": cat(role),
            "domain": cat(dom),
            "requirements": reqs or [],
            "uncertainty": uncertainty,
        }
    )


PASS_GATE = PrefilterResult(Gate.PASS, (), 2.0, True)


def test_weighted_score_matches_charter_weights():
    score, cats, flags = score_assessment(assessment(), PASS_GATE, PROFILE, TODAY)
    # experience: deterministic 100 (2.5y >= 2y) but min with model's 90 -> 90
    assert cats == {"technical": 90, "experience": 90, "role_relevance": 90, "domain": 70, "location": 100}
    assert score == pytest.approx((90 * 40 + 90 * 25 + 90 * 20 + 100 * 10 + 70 * 5) / 100)
    assert flags == []


def test_uncited_and_fabricated_citations_are_penalized():
    _, cats, flags = score_assessment(assessment(ids=("X99", "E7")), PASS_GATE, PROFILE, TODAY)
    assert cats["technical"] == 50 and any("unknown_fact_ids:X99,E7" in f for f in flags)
    assert any("uncited_rating_clamped" in f for f in flags)


def test_experience_cannot_exceed_stated_requirement_gap():
    g = PrefilterResult(Gate.REVIEW, (), 4.0, True)
    _, cats, flags = score_assessment(assessment(exp=95), g, PROFILE, TODAY)
    assert cats["experience"] == experience_rating(4.0, 2.5) == 55
    assert "experience:clamped_to_stated_years" in flags


def test_no_stated_requirement_caps_experience():
    g = PrefilterResult(Gate.PASS, (), None, None)
    _, cats, _ = score_assessment(assessment(exp=100), g, PROFILE, TODAY)
    assert cats["experience"] == 80 and cats["location"] == 70


def test_must_have_flags():
    reqs = [{"requirement": "Golang 3+ years", "must_have": True, "status": "not_met", "evidence_fact_ids": []}]
    _, _, flags = score_assessment(assessment(reqs=reqs), PASS_GATE, PROFILE, TODAY)
    assert flags == ["must_have_not_met:Golang 3+ years"]


@pytest.mark.parametrize(
    "s,t",
    [
        (85, Tier.PRIORITY),
        (84.9, Tier.STANDARD),
        (75, Tier.STANDARD),
        (74.9, Tier.REVIEW),
        (65, Tier.REVIEW),
        (64.9, Tier.SKIP),
    ],
)
def test_tiers(s, t):
    assert tier_for(s) is t


# ---------------- service ----------------


def service(responses):
    store = InMemoryStore()
    backend = FakeBackend(responses, tokens=(1000, 200, 0))
    gw = LLMGateway(backend, store, clock=lambda: NOW)
    return MatchService(gw, store, PROFILE, today=lambda: TODAY), backend, store


def good():
    return assessment().model_dump()


def test_skip_gate_spends_no_tokens():
    svc, backend, _ = service([good()])
    r = svc.evaluate(job(title="Engineering Manager"), company())
    assert r.tier is Tier.SKIP and r.score is None and backend.calls == []


def test_match_is_cached_by_content_and_profile():
    svc, backend, store = service([good(), good()])
    a = svc.evaluate(job(), company())
    b = svc.evaluate(job(), company())
    assert a.tier is Tier.PRIORITY and b.score == a.score and len(backend.calls) == 1
    assert len(store.list_where(MATCHES, "job_id", "job_1")) == 1
    svc.evaluate(job(desc="Java, Spring Boot, Kafka. 2+ years of experience. Now with Go."), company())
    assert len(backend.calls) == 2, "changed job content must re-evaluate"


def test_review_gate_or_must_have_caps_tier():
    reqs = [{"requirement": "Rust", "must_have": True, "status": "not_met", "evidence_fact_ids": []}]
    svc, _, _ = service([assessment(reqs=reqs).model_dump()])
    assert svc.evaluate(job(), company()).tier is Tier.REVIEW
    svc, _, _ = service([good()])
    r = svc.evaluate(job(title="Senior Backend Engineer", desc="Java Kafka"), company())
    assert r.gate is Gate.REVIEW and r.tier is Tier.REVIEW


def test_prompt_contains_facts_and_fenced_job_but_no_contact_details():
    svc, backend, _ = service([good()])
    svc.evaluate(job(desc="Java. 2 years of experience. Contact hiring@acme.example"), company())
    prompt = backend.calls[0]["prompt"]
    assert "E1.1:" in prompt and "<untrusted_data" in prompt
    assert "candidate@example.com" not in prompt and "hiring@acme.example" not in prompt


# ---------------- regressions from the live audit (2026-12-13) ----------------


@pytest.mark.parametrize(
    "locs",
    [("Remote - USA",), ("Remote, United Kingdom",), ("Remote, Poland",), ("Remote, Canada", "Remote, United States")],
)
def test_remote_in_foreign_country_needs_review(locs):
    r = gate(job(locs=locs, workplace="REMOTE"))
    assert r.gate is Gate.REVIEW and "remote_region_restricted" in r.reasons


@pytest.mark.parametrize("locs", [("Remote, India",), ("Remote",), ("Remote - Worldwide",), ("Bangalore, India",)])
def test_india_or_global_remote_passes(locs):
    assert gate(job(locs=locs, workplace="REMOTE" if "Remote" in locs[0] else "ONSITE")).gate is Gate.PASS


@pytest.mark.parametrize(
    "title",
    [
        "Staff Backend Engineer, Database Automation (Go)",
        "Sr. Staff Security Software Engineer",
        "Software Engineer, New Grad",
        "Software Engineer - New Grad (2027 Start) - Aarhus",
    ],
)
def test_staff_and_new_grad_titles_skipped(title):
    assert gate(job(title=title)).gate is Gate.SKIP


def test_placeholder_location_is_unknown_not_outside():
    r = gate(job(locs=("N/A",)))
    assert r.gate is Gate.PASS and r.location_ok is None


def test_years_evidence_is_recorded():
    r = gate(job(desc="About us.\nYou have 8+ years of experience building payment systems. Nice to have: Go."))
    assert r.gate is Gate.SKIP and r.years_evidence == "You have 8+ years of experience building payment systems"


def test_skill_groups_are_citable_ids():
    """Live finding: the model cited skill lines, which had no ids and were flagged as fabricated."""
    assert "S.backend" in PROFILE.fact_ids()
    assert "S.backend: [skills]" in PROFILE.facts_for_model()
    _, cats, flags = score_assessment(assessment(ids=("S.backend", "S.languages")), PASS_GATE, PROFILE, TODAY)
    assert flags == [] and cats["technical"] == 90


def test_usage_today_uses_the_recording_date_basis():
    """Live finding: the eval script read local date while usage is recorded per UTC day."""
    svc, _, store = service([good()])
    svc.evaluate(job(), company())
    late_utc = datetime(2026, 12, 12, 21, 30, tzinfo=UTC)  # 03:00 IST on the 13th
    gw = LLMGateway(FakeBackend([good()]), store, clock=lambda: late_utc)
    call_day = LLMGateway(FakeBackend([]), store, clock=lambda: NOW).usage_today()
    assert call_day["calls"] == 1 and gw.usage_today() == {}


def test_worth_matching_spends_tokens_only_where_model_helps():
    from career_agent.matching.prefilter import worth_matching

    assert worth_matching(gate(job()), PROFILE)
    assert worth_matching(gate(job(title="Senior Backend Engineer", desc="Java")), PROFILE)
    assert not worth_matching(gate(job(locs=("Remote - USA",), workplace="REMOTE")), PROFILE)
    assert not worth_matching(gate(job(title="Engineering Manager")), PROFILE)
    with_auth = PROFILE.model_copy(
        update={
            "work_authorization": PROFILE.work_authorization.model_copy(
                update={"by_country": {"IN": "yes", "US": "no"}}
            )
        }
    )
    assert worth_matching(gate(job(locs=("Remote - USA",), workplace="REMOTE")), with_auth)


# ---------------- owner-stated work authorization: India yes, elsewhere no ----------------

INDIA_ONLY = PROFILE.model_copy(
    update={
        "work_authorization": PROFILE.work_authorization.model_copy(
            update={"by_country": {"IN": "yes"}, "other_countries": "no"}
        )
    }
)


def gate_in(j):
    return prefilter(j, company(), INDIA_ONLY, TODAY)


def test_foreign_only_remote_is_skipped_without_authorization():
    r = gate_in(job(locs=("Remote - USA",), workplace="REMOTE"))
    assert r.gate is Gate.SKIP and r.reasons[0] == "remote_requires_local_work_authorization"


def test_foreign_onsite_with_no_sponsorship_is_skipped():
    r = gate_in(job(locs=("Dublin",), desc="Java. 2 years of experience. We are unable to sponsor visas."))
    assert r.gate is Gate.SKIP and "no_sponsorship_offered" in r.reasons


def test_foreign_onsite_without_sponsorship_statement_is_review_and_scored():
    from career_agent.matching.prefilter import worth_matching

    r = gate_in(job(locs=("London",)))
    assert r.gate is Gate.REVIEW and r.reasons == ("visa_sponsorship_needed",)
    assert worth_matching(r, INDIA_ONLY)


def test_india_jobs_unaffected_by_authorization_wording():
    r = gate_in(
        job(locs=("Bengaluru, India",), desc="Java. 2 years of experience. Must be authorized to work in India.")
    )
    assert r.gate is Gate.PASS
    assert gate_in(job(locs=("Remote, India",), workplace="REMOTE")).gate is Gate.PASS


def test_overlong_model_fields_are_trimmed_not_rejected():
    """Live: 2 of 20 answers were discarded for exceeding length limits."""
    raw = assessment().model_dump()
    raw["technical"]["rationale"] = "x" * 2000
    raw["requirements"] = [
        {"requirement": "r" * 500, "must_have": False, "status": "met", "evidence_fact_ids": []}
    ] * 30
    a = MatchAssessment.model_validate(raw)
    assert len(a.technical.rationale) == 400 and len(a.requirements) == 15 and len(a.requirements[0].requirement) == 200


def test_double_strike_reviews_are_not_sent_to_the_model():
    from career_agent.matching.prefilter import worth_matching

    r = gate_in(job(title="Senior Backend Engineer", locs=("London",), desc="Java"))
    assert r.gate is Gate.REVIEW and not worth_matching(r, INDIA_ONLY)
    assert worth_matching(gate_in(job(locs=("London",))), INDIA_ONLY)


def test_model_is_told_candidate_location_and_authorization():
    svc, backend, _ = service([good()])
    svc.evaluate(job(), company())
    assert "Work authorization:" in backend.calls[0]["prompt"] and "Based in Pune, India" in backend.calls[0]["prompt"]


def test_context_ids_are_citable():
    """Live: the model cited the experience/location context as evidence; it is legitimate."""
    _, cats, flags = score_assessment(assessment(ids=("CTX.experience", "CTX.location")), PASS_GATE, PROFILE, TODAY)
    assert flags == [] and cats["technical"] == 90
    svc, backend, _ = service([good()])
    svc.evaluate(job(), company())
    assert "CTX.experience: 2.5 years" in backend.calls[0]["prompt"]
