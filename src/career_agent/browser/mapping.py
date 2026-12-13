"""Deterministic mapping of form fields to verified candidate answers (charter §8, §9).

Ordered rules on the normalized label. Sensitive (demographic, disability, veteran, criminal, age...) and
legal declarations (consent, certification, terms) are NEVER answered automatically. Anything not covered
by the profile or the owner's approved answers is MISSING (required) or skipped (optional).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum

from career_agent.browser.schema import FieldKind, FormField, FormSchema
from career_agent.domain.profile import CandidateProfile


class AnswerSource(StrEnum):
    PROFILE = "PROFILE"
    WORK_AUTH = "WORK_AUTH"  # owner-configured authorization by country
    APPROVED_ANSWER = "APPROVED_ANSWER"
    RESUME_FILE = "RESUME_FILE"
    MANUAL_SENSITIVE = "MANUAL_SENSITIVE"
    MANUAL_DECLARATION = "MANUAL_DECLARATION"
    MISSING = "MISSING"
    SKIP_OPTIONAL = "SKIP_OPTIONAL"


AUTO_SOURCES = frozenset(
    {AnswerSource.PROFILE, AnswerSource.WORK_AUTH, AnswerSource.APPROVED_ANSWER, AnswerSource.RESUME_FILE}
)

_SENSITIVE = re.compile(
    r"\b(gender|sex|pronouns?|race|racial|ethnic\w*|hispanic|latin[oax]|veteran|disabilit\w*|sexual orientation|"
    r"transgender|lgbt\w*|religio\w*|caste|date of birth|birth ?date|\bage\b|marital|criminal|convict\w*|"
    r"arrest\w*|felony|nationality|citizenship status|photo)\b",
    re.I,
)
_DECLARATION = re.compile(
    r"(\bi (?:hereby )?(?:certify|confirm|agree|acknowledge|consent|understand|attest|declare)|\bterms\b|"
    r"privacy (?:policy|notice|statement)|\bgdpr\b|data (?:processing|retention)|\bsignature\b|"
    r"\bconsent\b|\backnowledg)",
    re.I,
)
_SPONSOR = re.compile(r"(sponsor\w*|visa)", re.I)
_YES_NO_QUESTION = re.compile(r"^(are|do|does|did|have|has|will|would|is|can|could|were|was)\b", re.I)
OPTION_KINDS = frozenset({FieldKind.SELECT, FieldKind.RADIO, FieldKind.COMBOBOX})
PROFILE_LABEL_MAX = 60  # profile answers fit short captions ("Email", "Current company"), not long questions

_AUTHORIZED = re.compile(
    r"(legally (?:authori[sz]ed|eligible)|authori[sz]ed to work|right to work|work permit|"
    r"eligible to work)",
    re.I,
)


@dataclass(frozen=True)
class FieldPlan:
    key: str
    label: str
    kind: FieldKind
    required: bool
    source: AnswerSource
    value: str | None = field(default=None, repr=False)  # PII; never logged
    rule: str = ""


@dataclass(frozen=True)
class FillPlan:
    url: str
    fields: tuple[FieldPlan, ...]
    resume_sha256: str | None

    @property
    def auto(self) -> list[FieldPlan]:
        return [f for f in self.fields if f.source in AUTO_SOURCES]

    @property
    def needs_owner(self) -> list[FieldPlan]:
        """Required fields the system will not answer: owner must provide or approve."""
        return [f for f in self.fields if f.required and f.source not in AUTO_SOURCES]

    def digest(self) -> str:
        """Binds an approval to the exact URL, answers and resume. Any change invalidates the approval."""
        body = json.dumps(
            {
                "url": self.url,
                "resume": self.resume_sha256,
                "fields": sorted((f.key, f.source.value, f.value or "") for f in self.fields),
            },
            sort_keys=True,
        )
        return hashlib.sha256(body.encode()).hexdigest()


def normalize_label(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", label.lower()).strip()


def _choose(field_: FormField, value: str) -> str | None:
    """For option fields, pick the visible option that matches the value; None if none does."""
    if field_.kind not in (FieldKind.SELECT, FieldKind.RADIO) or not field_.options:
        return value
    want = value.strip().lower()
    for opt in field_.options:
        if opt.strip().lower() == want:
            return opt
    for opt in field_.options:  # "Yes" vs "Yes, I am authorized"
        if opt.strip().lower().startswith(want + ",") or opt.strip().lower().startswith(want + " "):
            return opt
    return None


def _current_role(profile: CandidateProfile) -> tuple[str, str] | None:
    current = [r for r in profile.roles if r.kind == "employment" and r.end is None]
    return (current[0].employer, current[0].title) if current else None


def map_field(f: FormField, profile: CandidateProfile, job_country: str | None, today: date) -> FieldPlan:
    label = normalize_label(f.label)
    approved = {normalize_label(k): v for k, v in profile.approved_answers.items()}

    def plan(source: AnswerSource, value: str | None = None, rule: str = "") -> FieldPlan:
        if value is not None and source in AUTO_SOURCES:
            chosen = _choose(f, value)
            if chosen is None:  # our answer is not one of the offered options
                return FieldPlan(f.key, f.label, f.kind, f.required, AnswerSource.MISSING, None, rule + ":no_option")
            value = chosen
        return FieldPlan(f.key, f.label, f.kind, f.required, source, value, rule)

    if f.kind is FieldKind.PASSWORD:
        return plan(AnswerSource.MISSING, rule="password_is_auth_broker_only")
    if label in approved:
        # The owner's answer bank, matched on the exact question text, is the only way a sensitive or
        # declaration field is ever filled (charter §8: owner-configured, never guessed).
        return plan(AnswerSource.APPROVED_ANSWER, approved[label], "approved_exact")
    if _SENSITIVE.search(f.label):
        return plan(AnswerSource.MANUAL_SENSITIVE, rule="sensitive")
    if _DECLARATION.search(f.label):
        return plan(AnswerSource.MANUAL_DECLARATION, rule="declaration")

    ident = profile.identity
    first, _, last = ident.full_name.partition(" ")
    links = {k.lower(): v for k, v in ident.links.items()}
    role = _current_role(profile)

    if f.kind is FieldKind.FILE:
        if re.search(r"\b(resume|cv|curriculum)\b", label) or re.search(r"resume|(^|[^a-z])cv([^a-z]|$)", f.key, re.I):
            return plan(AnswerSource.RESUME_FILE, "resume", "resume")
        return plan(AnswerSource.MISSING if f.required else AnswerSource.SKIP_OPTIONAL, rule="file_other")

    rules: list[tuple[str, str | None, str]] = [
        (r"^(legal )?first name|^given name|^preferred (first )?name", first, "first_name"),
        (r"^(legal )?(last name|surname|family name)", last or None, "last_name"),
        (r"^(full )?name$|^full legal name|^your name", ident.full_name, "full_name"),
        (r"e ?mail", ident.email, "email"),
        (r"phone|mobile|contact number", ident.phone, "phone"),
        (r"linkedin", links.get("linkedin"), "linkedin"),
        (r"github", links.get("github"), "github"),
        (r"portfolio|personal (web)?site|^website", links.get("portfolio") or links.get("website"), "website"),
        (r"current (company|employer)|^(most recent )?(company|employer)$", role[0] if role else None, "employer"),
        (r"current (job )?title|^(job )?title$|current (role|position)", role[1] if role else None, "title"),
        (
            r"^(current )?(location|city)|where are you (located|based)|city of residence",
            f"{ident.city}, {ident.country}",
            "location",
        ),
        (r"notice period", f"{profile.preferences.notice_period_days} days", "notice_period"),
        (
            r"^(current )?country( of residence)?$|country of residence|where do you (currently )?(live|reside)",
            ident.country,
            "country",
        ),
    ]
    yes_no_question = f.kind in OPTION_KINDS and bool(_YES_NO_QUESTION.search(label))
    for pattern, value, rule in rules:
        if len(label) > PROFILE_LABEL_MAX or yes_no_question:
            break  # "Are you subject to ... agreements with your current employer?" is NOT the employer's name
        if re.search(pattern, label):
            if value is None:
                break
            return plan(AnswerSource.PROFILE, value, rule)

    if _SPONSOR.search(f.label) or _AUTHORIZED.search(f.label):
        auth = profile.work_authorization.by_country.get(job_country or "") if job_country else None
        if auth is None and job_country:
            auth = profile.work_authorization.other_countries
        yes_no = (
            f.kind in (FieldKind.RADIO, FieldKind.SELECT)
            and any(o.strip().lower().startswith(("yes", "no")) for o in f.options)
        ) or (f.kind is FieldKind.COMBOBOX and bool(_YES_NO_QUESTION.search(label)))  # options load on open
        if auth is None or not yes_no:  # free-text visa questions ("which visa?") are the owner's call
            return plan(
                AnswerSource.MISSING if f.required else AnswerSource.SKIP_OPTIONAL,
                rule="work_auth_unknown" if auth is None else "work_auth_freeform",
            )
        if _SPONSOR.search(f.label) and re.search(r"\b(require|need)", label):
            return plan(AnswerSource.WORK_AUTH, "No" if auth == "yes" else "Yes", "needs_sponsorship")
        if _AUTHORIZED.search(f.label):
            return plan(AnswerSource.WORK_AUTH, "Yes" if auth == "yes" else "No", "authorized")
        return plan(AnswerSource.MISSING if f.required else AnswerSource.SKIP_OPTIONAL, rule="work_auth_unclear")

    return plan(AnswerSource.MISSING if f.required else AnswerSource.SKIP_OPTIONAL, rule="unmapped")


def build_plan(
    schema: FormSchema, profile: CandidateProfile, job_country: str | None, today: date, resume_sha256: str | None
) -> FillPlan:
    return FillPlan(schema.url, tuple(map_field(f, profile, job_country, today) for f in schema.fields), resume_sha256)
