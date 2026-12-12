from datetime import UTC, datetime
from pathlib import Path

import pytest

from career_agent.agents.llm import FakeBackend, LLMGateway
from career_agent.documents.render import render_pdf, verify_extraction
from career_agent.documents.resume import ResumeTailoring, build_document, check_line, skill_label
from career_agent.documents.service import ResumeRejected, ResumeService
from career_agent.domain.ids import content_hash
from career_agent.domain.models import Job
from career_agent.domain.profile import load_profile
from career_agent.persistence.memory import InMemoryStore

PROFILE = load_profile(Path(__file__).parents[1] / "fixtures" / "profile_example.yaml")
FACTS = {f.fact_id: f for f in PROFILE.facts}
NOW = datetime(2026, 12, 13, 6, tzinfo=UTC)
VOCAB: set[str] = set()


def tailoring(**kw):
    base = {
        "summary": [{"fact_id": "E1.2", "text": "Built an internal AI agent portal using Google ADK and MCP."}],
        "roles": [
            {
                "role_id": "E1",
                "bullets": [
                    {
                        "fact_id": "E1.1",
                        "text": "Built Java 21 and Spring Boot microservices on Apache Kafka "
                        "processing 300+ daily reports.",
                    },
                    {
                        "fact_id": "E1.3",
                        "text": "Implemented distributed caching with Hazelcast and PostgreSQL persistence.",
                    },
                ],
            },
            {
                "role_id": "I1",
                "bullets": [
                    {"fact_id": "I1.1", "text": "Built a batch payout pipeline handling 10K+ payments per run."}
                ],
            },
        ],
        "projects": [{"fact_id": "P1.1", "text": "Document-to-JSON platform in Go with Kafka workflows and Gemini."}],
        "skills": [{"group_id": "S.backend", "items": ["Spring Boot", "Apache Kafka"]}],
        "award_ids": [],
    }
    base.update(kw)
    return ResumeTailoring.model_validate(base)


# ---------------- line checks ----------------


@pytest.mark.parametrize(
    "text,problem",
    [
        ("Built Java 21 and Spring Boot microservices on Apache Kafka processing 500+ daily reports.", "new_numbers"),
        ("Built Java 21 microservices on Kafka and Kubernetes processing 300+ daily reports.", "new_terms"),
        ("Built Java 21 services for Goldman Sachs processing 300+ daily reports.", "new_terms"),
        ("Led a team of 5 building Java 21 services processing 300+ daily reports.", "new_numbers"),
    ],
)
def test_check_line_catches_fabrication(text, problem):
    assert any(p.startswith(problem) for p in check_line(text, FACTS["E1.1"], VOCAB))


def test_check_line_allows_honest_rephrase():
    ok = "Delivered Java 21 and Spring Boot microservices on Apache Kafka, processing 300+ daily reports."
    assert check_line(ok, FACTS["E1.1"], VOCAB) == []


def test_check_line_rejects_padding():
    padded = (
        FACTS["E1.3"].text + " This dramatically improved everything across the whole organisation forever and ever."
    )
    assert "padded" in check_line(padded, FACTS["E1.3"], VOCAB)


def test_skill_labels():
    assert skill_label("ai_cloud") == "AI & Cloud" and skill_label("frontend_devops") == "Frontend & DevOps"
    assert skill_label("languages") == "Languages"


# ---------------- document assembly ----------------


def test_valid_tailoring_kept_and_identity_from_profile():
    doc = build_document(PROFILE, tailoring())
    assert doc.violations == []
    assert [rb.role.employer for rb in doc.roles] == ["Fictional Asset Co", "Fictional Payments"]
    assert [f for f, _ in doc.roles[0].bullets] == ["E1.1", "E1.3"]
    assert doc.skills == [("Backend", ["Spring Boot", "Apache Kafka"])]


def test_fabricated_line_falls_back_to_verbatim_fact():
    t = tailoring(
        roles=[
            {
                "role_id": "E1",
                "bullets": [
                    {"fact_id": "E1.1", "text": "Led Kubernetes migration for 1000+ daily reports at Google scale."}
                ],
            }
        ]
    )
    doc = build_document(PROFILE, t)
    assert doc.roles[0].bullets == [("E1.1", FACTS["E1.1"].text)]
    assert any(v.startswith("E1.1:") and "verbatim" in v for v in doc.violations)


def test_fact_cannot_move_to_another_role():
    t = tailoring(roles=[{"role_id": "I1", "bullets": [{"fact_id": "E1.1", "text": FACTS["E1.1"].text}]}])
    doc = build_document(PROFILE, t)
    assert "misplaced_fact:E1.1" in doc.violations
    internship = next(rb for rb in doc.roles if rb.role.fact_id == "I1")
    assert [f for f, _ in internship.bullets] == ["I1.1"], "role keeps its own facts, never another role's"


def test_unknown_facts_skills_and_awards_dropped():
    t = tailoring(
        summary=[{"fact_id": "X9", "text": "Invented things."}],
        skills=[
            {"group_id": "S.backend", "items": ["Spring Boot", "Kubernetes"]},
            {"group_id": "S.made_up", "items": ["X"]},
        ],
        award_ids=["E1.1", "NOPE"],
    )
    doc = build_document(PROFILE, t)
    assert doc.summary == [] and doc.awards == []
    assert doc.skills == [("Backend", ["Spring Boot"])]
    assert {"unknown_fact:X9", "unknown_skill_group:S.made_up", "bad_award:E1.1", "bad_award:NOPE"} <= set(
        doc.violations
    )


def test_role_never_dropped_from_history():
    doc = build_document(PROFILE, tailoring(roles=[]))
    assert [rb.role.fact_id for rb in doc.roles] == ["E1", "I1"]
    assert all(rb.bullets for rb in doc.roles)


# ---------------- rendering ----------------


def test_baseline_pdf_is_deterministic_and_extractable():
    doc = build_document(PROFILE)
    a, b = render_pdf(doc), render_pdf(doc)
    assert a.sha256 == b.sha256 and a.pdf.startswith(b"%PDF")
    assert verify_extraction(doc, a) == []
    assert "Fictional Asset Co" in a.extracted_text and a.pages <= 2


def test_every_selected_line_is_in_the_pdf_text():
    doc = build_document(PROFILE, tailoring())
    r = render_pdf(doc)
    assert verify_extraction(doc, r) == []


# ---------------- service ----------------


def job():
    d = "Backend engineer: Java, Spring Boot, Kafka. 2+ years of experience."
    return Job(
        job_id="job_1",
        company_id="acme",
        canonical_key="gh-internal:1",
        title="Backend Engineer",
        description_text=d,
        content_hash=content_hash(d),
        fingerprint="f",
        first_seen_at=NOW,
        last_seen_at=NOW,
    )


def test_service_tailors_with_fenced_job_and_no_contact_details():
    backend = FakeBackend([tailoring().model_dump()], tokens=(2000, 600, 300))
    svc = ResumeService(LLMGateway(backend, InMemoryStore(), clock=lambda: NOW), PROFILE)
    out = svc.tailor(job())
    assert out.violations == () and out.rendered.sha256 and out.usage.total == 2900
    prompt = backend.calls[0]["prompt"]
    assert "<untrusted_data" in prompt and "candidate@example.com" not in prompt


def test_service_rejects_unextractable_pdf(monkeypatch):
    import career_agent.documents.service as svc_mod

    monkeypatch.setattr(svc_mod, "verify_extraction", lambda d, r: ["not_extractable:x"])
    svc = ResumeService(LLMGateway(FakeBackend([]), InMemoryStore(), clock=lambda: NOW), PROFILE)
    with pytest.raises(ResumeRejected):
        svc.baseline()


# ---------------- live-run regressions (2026-12-13) ----------------


def test_dropping_attribution_words_is_caught():
    """Live: 'contributing to approximately EUR 200K' was rephrased as 'driving approximately EUR 200K'."""
    src = "Developed a platform, contributing to approximately 200K in annual savings."
    assert any(
        p.startswith("dropped_attribution")
        for p in check_line("Developed a platform, driving approximately 200K in annual savings.", src, VOCAB)
    )
    assert check_line("Developed a platform contributing to approximately 200K in yearly savings.", src, VOCAB) == []


def test_summary_may_not_repeat_a_bullet():
    t = tailoring(summary=[{"fact_id": "E1.1", "text": FACTS["E1.1"].text}])
    doc = build_document(PROFILE, t)
    assert doc.summary == [] and "summary_repeats_bullet:E1.1 -> dropped" in doc.violations


def test_one_page_caps_per_role_kind_and_projects():
    many = [{"fact_id": f, "text": FACTS[f].text} for f in ("I1.1",)] * 1
    t = tailoring(
        roles=[
            {"role_id": "E1", "bullets": [{"fact_id": f, "text": FACTS[f].text} for f in ("E1.1", "E1.2", "E1.3")]},
            {"role_id": "I1", "bullets": many},
        ],
        projects=[{"fact_id": "P1.1", "text": FACTS["P1.1"].text}] * 3,
    )
    doc = build_document(PROFILE, t)
    assert len(doc.projects) <= 2 and all(len(rb.bullets) <= 5 for rb in doc.roles)


def test_resume_call_bounds_thinking_and_allows_room():
    backend = FakeBackend([tailoring().model_dump()])
    ResumeService(LLMGateway(backend, InMemoryStore(), clock=lambda: NOW), PROFILE).tailor(job())
    assert backend.calls[0]["thinking"] == "low" and backend.calls[0]["max_output_tokens"] == 8192
