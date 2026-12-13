"""Owner's answer bank (config/private/answer_bank.yaml) and deterministic question -> key rules.

Values are the owner's own statements. Nothing here invents an answer: a rule either finds the owner's
value for a key, or returns nothing (the question then goes to the owner).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

ASK = "ASK_EACH_TIME"


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    @field_validator("*", mode="before")
    @classmethod
    def _to_str(cls, v: Any) -> Any:
        if isinstance(v, bool):
            return "yes" if v else "no"  # YAML turns bare yes/no into booleans
        if isinstance(v, int | float):
            return str(v)
        return "" if v is None else v


class Contact(_Section):
    linkedin_url: str = ""
    github_url: str = ""
    portfolio_url: str = ""
    preferred_first_name: str = ""
    pronouns: str = ASK


class Location(_Section):
    current_city: str = ""
    current_country: str = ""
    willing_to_relocate: str = ""
    relocation_note: str = ""
    work_mode_preference: str = ""
    willing_to_work_onsite: str = ""
    willing_to_travel: str = ""


class Availability(_Section):
    notice_period_days: str = ""
    notice_negotiable: str = ""
    earliest_start: str = ""
    currently_employed: str = ""


class Compensation(_Section):
    current_ctc_inr_lpa: str = ASK
    expected_ctc_inr_lpa: str = ""
    expected_comp_text_international: str = ASK
    comp_negotiable: str = ""


class Experience(_Section):
    total_years_professional: str = ""
    years_java: str = ""
    years_spring_boot: str = ""
    years_backend: str = ""
    years_typescript_react: str = ""
    years_python: str = ""
    years_go: str = ""
    years_kafka: str = ""
    years_cloud: str = ""
    people_management: str = ""


class Education(_Section):
    highest_degree: str = ""
    field_of_study: str = ""
    university: str = ""
    graduation_year: str = ""
    gpa: str = ASK
    graduated: str = ""


class History(_Section):
    previous_employers_extra: list[str] = Field(default_factory=list)
    employment_agreements_or_noncompete: str = ""
    employment_agreements_detail: str = ""
    relatives_at_company: str = ASK
    previously_applied_note: str = ASK

    @field_validator("previous_employers_extra", mode="before")
    @classmethod
    def _list(cls, v: Any) -> Any:
        return [] if v in (None, "") else v


class Sourcing(_Section):
    how_did_you_hear: str = ""
    referral_name: str = ""


class Interview(_Section):
    needs_accommodations: str = ""
    languages: str = ""
    over_18: str = ""


class Declarations(_Section):
    privacy_notice_acknowledgement: str = ASK
    certify_information_accurate: str = ASK
    background_check_consent: str = ASK
    data_retention_future_roles: str = ASK


class Sensitive(_Section):
    gender: str = ASK
    race_ethnicity: str = ASK
    hispanic_latino: str = ASK
    veteran_status: str = ASK
    disability_status: str = ASK
    sexual_orientation: str = ASK
    transgender: str = ASK
    date_of_birth: str = ASK
    nationality: str = ASK
    criminal_record: str = ASK


class Texts(_Section):
    elevator_pitch: str = ""
    reason_for_change: str = ""


class AnswerBank(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    contact: Contact = Contact()
    location: Location = Location()
    work_authorization: dict[str, str] = Field(default_factory=dict)
    availability: Availability = Availability()
    compensation: Compensation = Compensation()
    experience: Experience = Experience()
    education: Education = Education()
    history: History = History()
    sourcing: Sourcing = Sourcing()
    interview: Interview = Interview()
    declarations: Declarations = Declarations()
    sensitive: Sensitive = Sensitive()
    texts: Texts = Texts()

    @field_validator("work_authorization", mode="before")
    @classmethod
    def _auth(cls, v: Any) -> Any:
        out = {}
        for k, val in (v or {}).items():
            if isinstance(val, bool):
                val = "yes" if val else "no"
            val = "" if val is None else str(val).strip().lower()
            if val not in ("", "yes", "no", ASK.lower()):
                raise ValueError(f"work_authorization.{k} must be yes, no or empty")
            out[str(k).upper() if k != "other_countries" else k] = "" if val == ASK.lower() else val
        return out

    def get(self, key: str) -> str | None:
        """'section.field' -> value, or None if empty / ASK_EACH_TIME."""
        section, _, name = key.partition(".")
        value = getattr(getattr(self, section), name)
        if isinstance(value, list):
            return None
        value = str(value).strip()
        return None if not value or value == ASK else value

    def authorized(self, country: str | None) -> str | None:
        if not country:
            return None
        value = self.work_authorization.get(country.upper()) or self.work_authorization.get("other_countries")
        return value or None

    def keys(self) -> list[str]:
        out = []
        for name, field in type(self).model_fields.items():
            sub = getattr(self, name)
            if isinstance(sub, BaseModel):
                out += [f"{name}.{k}" for k in type(sub).model_fields if k != "previous_employers_extra"]
            del field
        return out

    def coverage(self) -> tuple[int, int, list[str]]:
        keys = self.keys()
        missing = [k for k in keys if self.get(k) is None]
        return len(keys) - len(missing), len(keys), missing


def load_answer_bank(path: Path) -> AnswerBank:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return AnswerBank.model_validate(data)


# ------------------------------------------------------------------------------------------- rules

SENSITIVE_RULES: list[tuple[str, str]] = [
    ("sensitive.hispanic_latino", r"hispanic|latin[oax]"),
    ("sensitive.race_ethnicity", r"\brace\b|ethnic"),
    ("sensitive.transgender", r"transgender"),
    ("sensitive.gender", r"\bgender\b|\bsex\b"),
    ("sensitive.veteran_status", r"veteran"),
    ("sensitive.disability_status", r"disabilit"),
    ("sensitive.sexual_orientation", r"sexual orientation"),
    ("sensitive.date_of_birth", r"date of birth|birth ?date"),
    ("sensitive.nationality", r"nationality|citizenship"),
    ("sensitive.criminal_record", r"criminal|convict|felony|arrest"),
    ("contact.pronouns", r"pronoun"),
]

DECLARATION_RULES: list[tuple[str, str]] = [
    ("declarations.background_check_consent", r"background (check|verification|screening)"),
    ("declarations.data_retention_future_roles", r"future (roles|opportunities|positions)|retain|retention"),
    ("declarations.certify_information_accurate", r"certify|true and (complete|accurate)|accurate and complete|attest"),
    ("declarations.privacy_notice_acknowledgement", r"privacy|gdpr|data processing|personal data"),
]

_TECH = [
    ("experience.years_java", r"\bjava\b(?!script)"),
    ("experience.years_spring_boot", r"spring"),
    ("experience.years_typescript_react", r"typescript|react"),
    ("experience.years_python", r"python"),
    ("experience.years_go", r"\bgo\b|golang"),
    ("experience.years_kafka", r"kafka"),
    ("experience.years_cloud", r"\b(cloud|gcp|aws|azure)\b"),
    ("experience.years_backend", r"back ?end"),
]

GENERAL_RULES: list[tuple[str, str]] = [
    ("contact.preferred_first_name", r"preferred (first )?name|name you( d| would)? prefer|nickname"),
    (
        "availability.earliest_start",
        r"earliest (possible )?start|when can you (start|join)|available to start|start date",
    ),
    ("availability.notice_negotiable", r"notice period.*(negotiable|buy ?out|earlier)|buy ?out"),
    ("availability.currently_employed", r"^are you currently employed|^currently employed"),
    (
        "history.employment_agreements_or_noncompete",
        r"non ?compete|post ?employment restriction|employment agreements?|restrictive covenant",
    ),
    ("history.relatives_at_company", r"relatives?|family members?"),
    ("location.willing_to_travel", r"\btravel"),
    (
        "location.willing_to_work_onsite",
        r"(work|commute) (from|to|in|at) (the|our|an) office|in ?office|on ?site|days a week in",
    ),
    ("sourcing.referral_name", r"referr(ed|al)|who referred"),
    ("sourcing.how_did_you_hear", r"how did you (hear|find|learn)|where did you (hear|find|learn|see)"),
    ("interview.needs_accommodations", r"accommodat|accessib|adjustments?"),
    ("interview.languages", r"languages? (do you )?(speak|proficien)|language proficiency|languages you speak"),
    ("interview.over_18", r"18 years|over 18|at least 18|legal age"),
    ("education.gpa", r"\b(c?gpa|grade point|percentage|cgpa)\b"),
    ("education.graduation_year", r"graduation (year|date)|year of graduation|when did you graduate"),
    ("education.field_of_study", r"field of study|\bmajor\b|discipline|specialization"),
    ("education.university", r"universit|college|institution|school"),
    ("education.graduated", r"^(have you|did you) (graduate|complete your degree)"),
    ("education.highest_degree", r"(highest )?(level of )?education|\bdegree\b|qualification"),
    ("experience.people_management", r"people management|direct reports|manag(ed|ing) (a team|people)"),
    ("texts.reason_for_change", r"reason for (leaving|change|looking)|why (are you )?(leaving|looking|changing)"),
    ("texts.elevator_pitch", r"tell us (a bit )?about yourself|brief summary|introduce yourself"),
]

_YES_NO_START = re.compile(r"^(are|do|does|did|have|has|will|would|is|can|could|were|was)\b")


@dataclass(frozen=True)
class BankHit:
    key: str
    value: str | None  # None = owner chose ASK_EACH_TIME / not filled


def lookup(
    bank: AnswerBank,
    label: str,
    *,
    text_field: bool,
    job_country: str | None,
    company_name: str | None,
    employers: list[str],
) -> BankHit | None:
    """Deterministic match for non-sensitive, non-declaration questions. `label` is normalized."""
    yes_no = bool(_YES_NO_START.search(label))

    if re.search(r"(previously|ever|formerly|before) (been )?(work|employ|consult|contract)", label):
        named = [e for e in employers if e and re.search(rf"\b{re.escape(e.lower())}\b", label)]
        if named:
            return BankHit("history.previous_employers", "Yes")
        if company_name and re.search(rf"\b{re.escape(company_name.lower())}\b|\bus\b|this company", label):
            worked = any(company_name.lower() == e.lower() for e in employers)
            return BankHit("history.previous_employers", "Yes" if worked else "No")
        return BankHit("history.previous_employers", None)

    if m := re.search(r"currently (located|location|based|living|residing) in (.+)", label):
        places = m.group(2)
        here = [p for p in (bank.location.current_country, bank.location.current_city) if p]
        if not here:
            return BankHit("location.current_country", None)
        return BankHit("location.current_country", "Yes" if any(p.lower() in places for p in here) else "No")

    if re.search(r"relocat", label):
        key = "location.willing_to_relocate" if (yes_no or not text_field) else "location.relocation_note"
        return BankHit(key, bank.get(key) or (bank.get("location.willing_to_relocate") if text_field else None))

    if re.search(r"(expected|desired|target) (annual )?(ctc|salary|compensation|pay)|salary expectation", label):
        key = (
            "compensation.expected_ctc_inr_lpa"
            if (job_country or "").upper() == "IN"
            else "compensation.expected_comp_text_international"
        )
        return BankHit(key, bank.get(key))
    if re.search(r"current (annual )?(ctc|salary|compensation|pay)", label):
        return BankHit("compensation.current_ctc_inr_lpa", bank.get("compensation.current_ctc_inr_lpa"))

    if re.search(r"years of|how many years|years experience", label):
        for key, pat in _TECH:
            if re.search(pat, label):
                return BankHit(key, bank.get(key))
        if re.search(r"(professional|relevant|total|work|industry|software|engineering)? ?experience", label):
            return BankHit("experience.total_years_professional", bank.get("experience.total_years_professional"))

    for key, pat in GENERAL_RULES:
        if re.search(pat, label):
            return BankHit(key, bank.get(key))
    return None


def sensitive_lookup(bank: AnswerBank, label: str) -> BankHit | None:
    for key, pat in SENSITIVE_RULES:
        if re.search(pat, label):
            return BankHit(key, bank.get(key))
    return None


def declaration_lookup(bank: AnswerBank, label: str) -> BankHit | None:
    for key, pat in DECLARATION_RULES:
        if re.search(pat, label):
            return BankHit(key, bank.get(key))
    return None


KEY_DESCRIPTIONS: dict[str, str] = {
    "contact.preferred_first_name": "name the candidate prefers to be called",
    "location.willing_to_relocate": "yes/no: willing to relocate",
    "location.work_mode_preference": "preferred work mode remote/hybrid/onsite",
    "location.willing_to_work_onsite": "yes/no: able to work from the office / onsite",
    "location.willing_to_travel": "willingness to travel for work",
    "availability.notice_period_days": "notice period length",
    "availability.earliest_start": "earliest start date / when the candidate can join",
    "availability.currently_employed": "yes/no: currently employed",
    "availability.notice_negotiable": "yes/no: notice period negotiable / buyout possible",
    "compensation.expected_ctc_inr_lpa": "expected salary for an India role",
    "compensation.expected_comp_text_international": "expected salary for a role outside India",
    "compensation.current_ctc_inr_lpa": "current salary",
    "experience.total_years_professional": "total years of professional experience",
    "experience.years_java": "years of Java experience",
    "experience.years_backend": "years of backend experience",
    "experience.people_management": "yes/no: has managed people",
    "education.highest_degree": "highest degree",
    "education.university": "university / college",
    "education.graduation_year": "graduation year",
    "education.field_of_study": "field of study / major",
    "history.employment_agreements_or_noncompete": "yes/no: bound by non-compete or post-employment restrictions",
    "sourcing.how_did_you_hear": "how the candidate heard about the job",
    "interview.needs_accommodations": "accommodations needed for interviews",
    "interview.languages": "languages spoken",
    "interview.over_18": "yes/no: at least 18 years old",
    "texts.reason_for_change": "why the candidate is looking for a new job",
    "texts.elevator_pitch": "short self-introduction",
}
