"""Tailored resume generation: Gemini selects/rephrases, deterministic code validates and renders."""

from __future__ import annotations

from dataclasses import dataclass

from career_agent.agents.llm import LLMGateway, Usage
from career_agent.documents.render import RenderedResume, render_pdf, verify_extraction
from career_agent.documents.resume import TAILOR_INSTRUCTIONS, ResumeDocument, ResumeTailoring, build_document
from career_agent.domain.models import Job
from career_agent.domain.profile import CandidateProfile

PROMPT_VERSION = "resume-v2"


class ResumeRejected(Exception):
    """The rendered PDF failed the ATS extraction or length check; nothing should be sent."""


@dataclass(frozen=True)
class TailoredResume:
    job_id: str
    document: ResumeDocument
    rendered: RenderedResume
    violations: tuple[str, ...]  # lines replaced by verbatim facts or dropped
    usage: Usage | None
    prompt_version: str = PROMPT_VERSION


class ResumeService:
    def __init__(self, gateway: LLMGateway, profile: CandidateProfile, model: str = "gemini-3.8-flash") -> None:
        self._gw = gateway
        self._profile = profile
        self._model = model

    def baseline(self) -> TailoredResume:
        doc = build_document(self._profile)
        return self._finish("baseline", doc, None)

    def tailor(self, job: Job) -> TailoredResume:
        roles = "\n".join(f"{r.fact_id}: {r.title} at {r.employer}" for r in self._profile.roles)
        res = self._gw.generate(
            task="resume",
            model=self._model,
            instructions=TAILOR_INSTRUCTIONS,
            trusted={"candidate_facts": self._profile.facts_for_model(), "role_ids": roles},
            untrusted={"job_posting": f"Title: {job.title}\n\n{job.description_text}"},
            schema=ResumeTailoring,
            max_output_tokens=8192,
            thinking="low",
        )
        doc = build_document(self._profile, res.value)
        return self._finish(job.job_id, doc, res.usage)

    def _finish(self, job_id: str, doc: ResumeDocument, usage: Usage | None) -> TailoredResume:
        rendered = render_pdf(doc)
        problems = verify_extraction(doc, rendered)
        if problems:
            raise ResumeRejected("; ".join(problems))
        return TailoredResume(job_id, doc, rendered, tuple(doc.violations), usage)
