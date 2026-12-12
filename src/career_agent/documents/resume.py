"""Truthful tailored resumes (charter §8).

Division of labour:
  * The model only SELECTS and ORDERS facts and may lightly REPHRASE them, citing fact ids.
  * Employers, titles, dates, education, contact details: always taken from the profile, never the model.
  * validate_tailoring() checks every rephrased line against its source fact: no new numbers,
    no new technologies/proper nouns, no cross-role moves. A failing line is replaced by the
    verbatim fact text (safe fallback) and recorded as a violation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator

from career_agent.domain.profile import CandidateProfile, Fact, Role

MAX_ROLE_BULLETS = 6  # schema bound; per-kind caps below keep it to about one page
CAP_BULLETS = {"employment": 5, "internship": 2}
MAX_PROJECTS = 2
MAX_SUMMARY = 2
MAX_SUMMARY_CHARS = 200
# Attribution/hedge wording that limits a claim. If the source has it, the rephrase must keep it:
# live run 2026-12-13 turned "contributing to approximately €200K" into "driving approximately €200K".
HEDGES = (
    "contribut",
    "approximately",
    "approx",
    "around",
    "about",
    "support",
    "help",
    "assist",
    "with the",
    "as part of",
    "part of",
    "co-",
    "jointly",
    "collaborat",
    "partially",
    "participat",
)
_NUM = re.compile(r"[€$₹]?\d+(?:[.,]\d+)*\s*(?:%|\+|k\b|K\b|x\b|/10)?")
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9+#./-]*")
# Lower-case technology words that must not appear unless the source has them.
TECH_LEXICON = frozenset(
    "java kotlin scala go golang python rust ruby rails php c# .net node.js nodejs react angular vue next.js "
    "typescript javascript spring kafka rabbitmq redis hazelcast postgresql postgres mysql oracle mongodb cassandra "
    "dynamodb elasticsearch spark pyspark hive hadoop flink airflow kubernetes k8s docker openshift terraform aws gcp "
    "azure s3 lambda graphql grpc rest microservices adk mcp rag llm gemini openai langchain tensorflow pytorch "
    "jenkins haskell purescript selenium fiber jwt swift android ios".split()
)


# ---------- model output (untrusted) ----------


def _trim(n: int) -> BeforeValidator:
    """Trim over-long model output instead of discarding the whole answer."""

    def f(v: Any) -> Any:
        return v[:n] if isinstance(v, str | list) else v

    return BeforeValidator(f)


class Line(BaseModel):
    fact_id: str
    text: Annotated[str, _trim(400)]  # length is judged by check_line ("padded")


class RoleBullets(BaseModel):
    role_id: str
    bullets: Annotated[list[Line], _trim(MAX_ROLE_BULLETS)]


class SkillPick(BaseModel):
    group_id: str  # S.<category>
    items: Annotated[list[str], _trim(12)]


class ResumeTailoring(BaseModel):
    summary: Annotated[list[Line], _trim(MAX_SUMMARY)]
    roles: Annotated[list[RoleBullets], _trim(8)]
    projects: Annotated[list[Line], _trim(MAX_PROJECTS)]
    skills: Annotated[list[SkillPick], _trim(6)]
    award_ids: Annotated[list[str], _trim(5)]


TAILOR_INSTRUCTIONS = (
    "Tailor a ONE-PAGE resume for the job using ONLY the candidate facts. For each role id, choose and order the "
    f"most relevant achievement facts that belong to that role (max {CAP_BULLETS['employment']} for employment, "
    f"{CAP_BULLETS['internship']} per internship), citing fact_id. Keep attribution words exactly "
    "(contributing to, supported, helped, with the X team, approximately). You may "
    "lightly rephrase for clarity and to mirror the job's vocabulary ONLY where the fact already supports it. Never "
    "add numbers, technologies, employers, clients, titles, scope or outcomes that are not in that exact fact. "
    f"Write up to {MAX_SUMMARY} short summary lines (under {MAX_SUMMARY_CHARS} characters) based on facts NOT used "
    "as bullets, each citing its fact; never describe the candidate with titles or labels not in the facts. "
    f"Pick up to {MAX_PROJECTS} "
    "projects, skill items copied exactly from the S.* groups (most relevant first), and relevant award ids. "
    "No keyword stuffing, no invisible text, no first person."
)


# ---------- deterministic document ----------


@dataclass(frozen=True)
class RoleBlock:
    role: Role
    bullets: list[tuple[str, str]]  # (fact_id, text)


@dataclass
class ResumeDocument:
    profile_version: int
    name: str
    contact_line: str
    summary: list[tuple[str, str]]
    roles: list[RoleBlock]
    projects: list[tuple[str, str]]
    skills: list[tuple[str, list[str]]]  # (label, items)
    education: list[tuple[str, str]]
    awards: list[tuple[str, str]]
    violations: list[str] = field(default_factory=list)

    def all_lines(self) -> list[str]:
        out = [t for _, t in self.summary]
        for rb in self.roles:
            out += [t for _, t in rb.bullets]
        out += [t for _, t in self.projects] + [t for _, t in self.education] + [t for _, t in self.awards]
        return out

    def cited_fact_ids(self) -> list[str]:
        ids = [f for f, _ in self.summary] + [f for rb in self.roles for f, _ in rb.bullets]
        return ids + [f for f, _ in self.projects] + [f for f, _ in self.education] + [f for f, _ in self.awards]


def _numbers(text: str) -> set[str]:
    return {
        re.sub(r"[\s,]", "", m.group(0)).lower() for m in _NUM.finditer(text) if any(c.isdigit() for c in m.group(0))
    }


def _suspect_terms(text: str) -> set[str]:
    """Proper nouns / acronyms / known tech words: things a rephrase must not introduce."""
    out = set()
    words = _WORD.findall(text)
    for i, w in enumerate(words):
        lw = w.lower().rstrip(".,;:")
        if lw in TECH_LEXICON:
            out.add(lw)
        elif any(c.isupper() for c in w[1:]) or (w[0].isupper() and i > 0) or any(c.isdigit() for c in w):
            out.add(lw)
    return out


def check_line(text: str, source: Fact | str, vocabulary: set[str]) -> list[str]:
    """Problems with a rephrased line vs its source. Empty list = acceptable."""
    src = source.text if isinstance(source, Fact) else source
    problems = []
    new_numbers = _numbers(text) - _numbers(src)
    if new_numbers:
        problems.append(f"new_numbers:{sorted(new_numbers)}")
    src_terms = {w.lower().rstrip(".,;:") for w in _WORD.findall(src)}
    new_terms = {t for t in _suspect_terms(text) if t not in src_terms and t not in vocabulary}
    if new_terms:
        problems.append(f"new_terms:{sorted(new_terms)}")
    if len(text) > max(len(src) * 1.35, len(src) + 60):
        problems.append("padded")
    lost = [h for h in HEDGES if h in src.lower() and h not in text.lower()]
    if lost:
        problems.append(f"dropped_attribution:{lost}")
    if not text.strip():
        problems.append("empty")
    return problems


def _vocabulary(profile: CandidateProfile) -> set[str]:
    """Owner-stated skills and role/employer names: allowed in any line."""
    vocab: set[str] = set()
    for items in profile.skills.values():
        for item in items:
            vocab |= {w.lower().rstrip(".,;:") for w in _WORD.findall(item)}
    for r in profile.roles:
        vocab |= {w.lower().rstrip(".,;:") for w in _WORD.findall(f"{r.employer} {r.title}")}
    return vocab


_LABEL_WORDS = {"ai": "AI", "devops": "DevOps", "ml": "ML", "api": "API", "apis": "APIs"}


def skill_label(category: str) -> str:
    """'ai_cloud' -> 'AI & Cloud', 'frontend_devops' -> 'Frontend & DevOps'."""
    words = [_LABEL_WORDS.get(w, w.capitalize()) for w in category.split("_")]
    return " & ".join(words) if len(words) == 2 else " ".join(words)


def _fmt_month(ym: str | None) -> str:
    if ym is None:
        return "Present"
    y, m = ym.split("-")
    return f"{['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][int(m) - 1]} {y}"


def role_dates(role: Role) -> str:
    return f"{_fmt_month(role.start)} \u2013 {_fmt_month(role.end)}"  # en dash


def build_document(profile: CandidateProfile, tailoring: ResumeTailoring | None = None) -> ResumeDocument:
    """Assemble a resume. tailoring=None gives the deterministic baseline (all facts, profile order)."""
    facts = {f.fact_id: f for f in profile.facts}
    vocab = _vocabulary(profile)
    violations: list[str] = []
    used: set[str] = set()

    def accept(line: Line, allowed_kinds: set[str], parent: str | None = None) -> tuple[str, str] | None:
        fact = facts.get(line.fact_id)
        if fact is None:
            violations.append(f"unknown_fact:{line.fact_id}")
            return None
        if fact.kind not in allowed_kinds or (parent is not None and fact.parent != parent):
            violations.append(f"misplaced_fact:{line.fact_id}")
            return None
        if line.fact_id in used and parent is not None:
            violations.append(f"duplicate_fact:{line.fact_id}")
            return None
        problems = check_line(line.text, fact, vocab)
        used.add(line.fact_id)
        if parent is None and len(line.text) > MAX_SUMMARY_CHARS and allowed_kinds != {"project"}:
            problems.append("summary_too_long")
        if problems:
            violations.append(f"{line.fact_id}:" + ";".join(problems) + " -> verbatim")
            return (fact.fact_id, fact.text)
        return (fact.fact_id, line.text.strip())

    contact = " · ".join(
        x
        for x in [
            profile.identity.city + ", " + profile.identity.country,
            profile.identity.email,
            profile.identity.phone or "",
            *profile.identity.links.values(),
        ]
        if x
    )

    if tailoring is None:
        roles = [
            RoleBlock(r, [(f.fact_id, f.text) for f in profile.facts if f.parent == r.fact_id]) for r in profile.roles
        ]
        projects = [(f.fact_id, f.text) for f in profile.facts if f.kind == "project"][:MAX_PROJECTS]
        skills = [(skill_label(cat), items) for cat, items in profile.skills.items()]
        awards = [(f.fact_id, f.text) for f in profile.facts if f.kind == "award"]
        summary: list[tuple[str, str]] = []
    else:
        by_role = {rb.role_id: rb for rb in tailoring.roles}
        roles = []
        for r in profile.roles:  # order and identity always from the profile
            chosen = by_role.get(r.fact_id)
            lines = [accept(b, {"achievement"}, parent=r.fact_id) for b in (chosen.bullets if chosen else [])]
            bullets = [x for x in lines if x][: CAP_BULLETS[r.kind]]
            if not bullets:  # never drop a role from the history
                bullets = [(f.fact_id, f.text) for f in profile.facts if f.parent == r.fact_id][:2]
            roles.append(RoleBlock(r, bullets))
        bullet_ids = {f for rb in roles for f, _ in rb.bullets}
        summary = []
        for s_line in tailoring.summary[:MAX_SUMMARY]:
            if s_line.fact_id in bullet_ids:  # a summary that repeats a bullet adds nothing
                violations.append(f"summary_repeats_bullet:{s_line.fact_id} -> dropped")
                continue
            x = accept(s_line, {"achievement", "project", "education", "award"})
            if x:
                summary.append(x)
        projects = [x for x in (accept(p, {"project"}) for p in tailoring.projects) if x][:MAX_PROJECTS]
        skills = []
        groups = profile.skill_ids()
        for pick in tailoring.skills:
            allowed = groups.get(pick.group_id)
            if allowed is None:
                violations.append(f"unknown_skill_group:{pick.group_id}")
                continue
            kept = [i for i in pick.items if i in allowed]
            dropped = [i for i in pick.items if i not in allowed]
            if dropped:
                violations.append(f"{pick.group_id}:dropped_unknown_skills:{dropped}")
            if kept:
                skills.append((skill_label(pick.group_id.removeprefix("S.")), kept))
        awards = []
        for aid in tailoring.award_ids:
            f = facts.get(aid)
            if f is None or f.kind != "award":
                violations.append(f"bad_award:{aid}")
            else:
                awards.append((f.fact_id, f.text))

    education = [(f.fact_id, f.text) for f in profile.facts if f.kind == "education"]
    return ResumeDocument(
        profile_version=profile.profile_version,
        name=profile.identity.full_name,
        contact_line=contact,
        summary=summary,
        roles=roles,
        projects=projects,
        skills=skills,
        education=education,
        awards=awards,
        violations=violations,
    )
