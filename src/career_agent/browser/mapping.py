"""Deterministic mapping of form fields to verified candidate answers (charter §8, §9).

Ordered rules on the normalized label. Sensitive (demographic, disability, veteran, criminal, age...) and
legal declarations (consent, certification, terms) are NEVER answered automatically. Anything not covered
by the profile or the owner's approved answers is MISSING (required) or skipped (optional).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum

from career_agent.browser.schema import FieldKind, FormField, FormSchema
from career_agent.domain.answers import AnswerBank, declaration_lookup, lookup, sensitive_lookup
from career_agent.domain.profile import CandidateProfile

# LLM fallback: given a question, return the answer-bank KEY it asks for (or None). Never a value.
KeyMatcher = Callable[[FormField], str | None]
DECLINE_VALUE = re.compile(r"^decline", re.I)
DECLINE_OPTION = re.compile(
    r"decline|prefer not|don.?t wish|do not wish|not to (say|disclose|answer|self)|choose not|rather not", re.I
)


class AnswerSource(StrEnum):
    PROFILE = "PROFILE"
    WORK_AUTH = "WORK_AUTH"  # owner-configured authorization by country
    APPROVED_ANSWER = "APPROVED_ANSWER"
    RESUME_FILE = "RESUME_FILE"
    MANUAL_SENSITIVE = "MANUAL_SENSITIVE"
    MANUAL_DECLARATION = "MANUAL_DECLARATION"
    MISSING = "MISSING"
    SKIP_OPTIONAL = "SKIP_OPTIONAL"
    LLM_DRAFT = "LLM_DRAFT"  # Gemini answer from profile facts, filled for the owner to read (blue outline)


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
    if DECLINE_VALUE.search(want):  # "Decline to self-identify" -> whatever decline wording this form uses
        return next((o for o in field_.options if DECLINE_OPTION.search(o)), None)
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


def map_field(
    f: FormField,
    profile: CandidateProfile,
    job_country: str | None,
    today: date,
    bank: AnswerBank | None = None,
    company_name: str | None = None,
    matcher: KeyMatcher | None = None,
) -> FieldPlan:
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
        hit = sensitive_lookup(bank, label) if bank else None
        if hit and hit.value:  # owner's own standing answer (usually "Decline to self-identify")
            return plan(AnswerSource.APPROVED_ANSWER, hit.value, f"bank:{hit.key}")
        return plan(AnswerSource.MANUAL_SENSITIVE, rule="sensitive")
    if _DECLARATION.search(f.label):
        hit = declaration_lookup(bank, label) if bank else None
        if hit and (hit.value or "").lower() == "yes":  # owner opted in to this declaration
            return plan(AnswerSource.APPROVED_ANSWER, "Yes", f"bank:{hit.key}")
        return plan(AnswerSource.MANUAL_DECLARATION, rule="declaration")

    ident = profile.identity
    first, _, last = ident.full_name.partition(" ")
    links = {k.lower(): v for k, v in ident.links.items()}
    if bank:
        for name, key in (
            ("linkedin", "contact.linkedin_url"),
            ("github", "contact.github_url"),
            ("portfolio", "contact.portfolio_url"),
        ):
            links[name] = bank.get(key) or links.get(name)  # type: ignore[assignment]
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
        # Owner rule (2026-12-14): authorized without sponsorship only in India, so a job anywhere else is
        # "Yes, I will require sponsorship". The job's countries decide; unknown or mixed -> owner.
        auths = {c: _authorized(c, profile, bank) for c in _countries(job_country)}
        values = set(auths.values())
        auth = values.pop() if len(values) == 1 else None
        yes_no = (
            f.kind in (FieldKind.RADIO, FieldKind.SELECT)
            and any(o.strip().lower().startswith(("yes", "no")) for o in f.options)
        ) or (f.kind is FieldKind.COMBOBOX and bool(_YES_NO_QUESTION.search(label)))  # options load on open
        if auth is None or not yes_no:  # unknown/mixed countries, or free text ("which visa?"): owner decides
            reason = "work_auth_freeform" if auth else ("work_auth_mixed" if len(auths) > 1 else "work_auth_unknown")
            return plan(AnswerSource.MISSING if f.required else AnswerSource.SKIP_OPTIONAL, rule=reason)
        if _SPONSOR.search(f.label) and re.search(r"\b(require|need)", label):
            return plan(AnswerSource.WORK_AUTH, "No" if auth == "yes" else "Yes", "needs_sponsorship")
        if _AUTHORIZED.search(f.label):
            return plan(AnswerSource.WORK_AUTH, "Yes" if auth == "yes" else "No", "authorized")
        return plan(AnswerSource.MISSING if f.required else AnswerSource.SKIP_OPTIONAL, rule="work_auth_unclear")

    unanswered = AnswerSource.MISSING if f.required else AnswerSource.SKIP_OPTIONAL
    if bank:
        employers = [r.employer for r in profile.roles] + list(bank.history.previous_employers_extra)
        hit = lookup(
            bank,
            label,
            text_field=f.kind not in OPTION_KINDS,
            job_country=job_country,
            company_name=company_name,
            employers=employers,
        )
        if hit is not None:
            return _bank_plan(plan, f, label, hit.key, hit.value, unanswered, "bank")
        if matcher is not None and f.required:
            matched = matcher(f)
            if matched:
                return _bank_plan(plan, f, label, matched, bank.get(matched), unanswered, "llm")
    return plan(unanswered, rule="unmapped")


def _countries(job_country: str | None) -> list[str]:
    """`job_country` may list several codes ("CA,GB,PL") for multi-country postings."""
    return sorted({c.strip().upper() for c in (job_country or "").split(",") if c.strip()})


def _authorized(country: str, profile: CandidateProfile, bank: AnswerBank | None) -> str | None:
    auth = bank.authorized(country) if bank else None
    if auth is None:
        auth = profile.work_authorization.by_country.get(country) or profile.work_authorization.other_countries
    return auth


def _bank_plan(
    plan: Callable[..., FieldPlan],
    f: FormField,
    label: str,
    key: str,
    value: str | None,
    unanswered: AnswerSource,
    via: str,
) -> FieldPlan:
    if value is None:  # owner chose ASK_EACH_TIME or has not filled it in
        return plan(unanswered, rule=f"{via}:{key}:ask")
    yes_no_question = f.kind in OPTION_KINDS and bool(_YES_NO_QUESTION.search(label))
    if yes_no_question and value.strip().lower() not in ("yes", "no"):
        return plan(unanswered, rule=f"{via}:{key}:not_yes_no")
    if yes_no_question:
        value = value.strip().capitalize()
    return plan(AnswerSource.APPROVED_ANSWER, value, f"{via}:{key}")


def build_plan(
    schema: FormSchema,
    profile: CandidateProfile,
    job_country: str | None,
    today: date,
    resume_sha256: str | None,
    bank: AnswerBank | None = None,
    company_name: str | None = None,
    matcher: KeyMatcher | None = None,
) -> FillPlan:
    return FillPlan(
        schema.url,
        tuple(map_field(f, profile, job_country, today, bank, company_name, matcher) for f in schema.fields),
        resume_sha256,
    )
