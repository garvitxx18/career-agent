"""Typed domain entities (charter §10). Timestamps are timezone-aware UTC."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from career_agent.domain.enums import (
    Actor,
    ApplicationState,
    AutomationPermission,
    DiscoveryPermission,
    ExternalAction,
    Mode,
    SupportStage,
)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware (UTC)")
    return value.astimezone(UTC)


UtcDatetime = Annotated[datetime, AfterValidator(_utc)]


def utcnow() -> datetime:
    return datetime.now(UTC)


class Entity(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    def to_doc(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


# ---------- Registry ----------


class Company(Entity):
    """Registry row (charter §5). Unknown permission is never automation permission."""

    model_config = ConfigDict(extra="allow", frozen=True)  # registry carries free-form evidence fields

    company_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    name: str
    official_domain: str
    careers_url: str | None = None
    allowed_destinations: list[str] = Field(default_factory=list)
    ats_vendor: str = "UNKNOWN"
    ats_tenant: str | None = None
    discovery_method: str | None = None
    discovery_permission: DiscoveryPermission = DiscoveryPermission.UNKNOWN
    application_automation_permission: AutomationPermission = AutomationPermission.UNKNOWN
    support_stage: SupportStage = SupportStage.S0_UNVERIFIED
    last_verified: date | None = None
    blockers: list[str] = Field(default_factory=list)


# ---------- Jobs ----------


class SourceRecord(Entity):
    """Provenance: one place this canonical job was seen (charter §5)."""

    source_key: str  # "greenhouse:stripe:1234567" | "manual:<url-hash>"
    feed_key: str | None  # "greenhouse:stripe" for feeds; None for manual imports (never auto-closed)
    kind: str  # greenhouse_api | lever_api | ashby_api | manual_import
    posting_id: str
    source_url: str
    posting_url: str | None = None
    first_seen_at: UtcDatetime
    last_seen_at: UtcDatetime


class Job(Entity):
    """Canonical job: one per (company, requisition or ATS job group)."""

    job_id: str
    company_id: str
    canonical_key: str  # "req:<id>" | "gh-internal:<id>" | "lever:<id>" | "ashby:<id>" | "manual:<hash>"
    requisition_id: str | None = None
    requisition_verified: bool = False
    title: str
    locations: list[str] = Field(default_factory=list)
    workplace: str = "UNKNOWN"
    employment_type: str | None = None
    department: str | None = None
    official_url: str | None = None
    apply_url: str | None = None
    description_text: str = ""
    content_hash: str
    fingerprint: str  # provisional fingerprint for repost detection
    revision: int = 1
    description_changed_at: UtcDatetime | None = None
    employer_posted_at: UtcDatetime | None = None  # as reported by the employer, may be absent
    first_seen_at: UtcDatetime  # when *we* first saw it (distinct from employer_posted_at)
    last_seen_at: UtcDatetime
    last_verified_at: UtcDatetime | None = None
    is_open: bool = True
    closed_at: UtcDatetime | None = None
    reopened_at: UtcDatetime | None = None
    feed_misses: dict[str, int] = Field(default_factory=dict)
    repost_of: str | None = None
    duplicate_of: str | None = None  # an OPEN job with identical title/location/description
    sources: list[SourceRecord] = Field(default_factory=list)
    needs_review: list[str] = Field(default_factory=list)


# ---------- Candidate ----------


class CandidateFact(Entity):
    fact_id: str
    profile_version: int
    kind: str  # employment | project | skill | achievement | education | preference
    text: str
    start: str | None = None  # YYYY-MM
    end: str | None = None
    evidence: str | None = None


# ---------- Applications ----------


class Application(Entity):
    application_id: str
    candidate_id: str
    company_id: str
    requisition_id: str
    job_id: str
    state: ApplicationState = ApplicationState.DISCOVERED
    # Set when a submission may have left the system (SUBMITTING reached). Once true,
    # the application can never re-enter the pre-submission path (no duplicate sends).
    submission_attempted: bool = False
    external_receipt_id: str | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime
    version: int = 0


class ApprovalBinding(Entity):
    """Everything an approval is bound to (ADR-0005). Any change -> different digest."""

    application_id: str
    requisition_id: str
    job_snapshot_hash: str
    profile_version: int
    answer_set_hash: str
    resume_sha256: str
    destination_host: str
    adapter_version: str
    policy_version: str
    allowed_operation: ExternalAction

    def digest(self) -> str:
        payload = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode()).hexdigest()


class Approval(Entity):
    approval_id: str
    binding: ApprovalBinding
    binding_digest: str
    approved_by: Actor
    created_at: UtcDatetime
    expires_at: UtcDatetime
    used_at: UtcDatetime | None = None


class AuditEvent(Entity):
    event_id: str
    at: UtcDatetime
    actor: Actor
    kind: str
    subject_id: str
    from_state: ApplicationState | None = None
    to_state: ApplicationState | None = None
    reason: str = ""
    evidence: dict[str, str] = Field(default_factory=dict)


class SystemSettings(Entity):
    mode: Mode = Mode.DISCOVERY_ONLY
    paused: bool = False  # global kill switch
    max_applications_per_day: int = Field(default=0, ge=0)  # zero real submissions until pilot
    daily_token_budget: int = Field(default=400_000, ge=0)
    policy_version: str = "policy-v1"
    updated_at: UtcDatetime | None = None
    updated_by: Actor | None = None
