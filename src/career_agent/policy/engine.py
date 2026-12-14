"""Deterministic policy engine (ADR-0005). No model can call or modify it.

evaluate() is called at *execution* time, not only at queue time.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from career_agent.domain.enums import Actor, AutomationPermission, DiscoveryPermission, ExternalAction, Mode
from career_agent.domain.models import Approval, ApprovalBinding, Company, SystemSettings


class Verdict(StrEnum):
    ALLOW = "ALLOW"
    DENY = "DENY"
    REQUIRE_APPROVAL = "REQUIRE_APPROVAL"


@dataclass(frozen=True)
class Decision:
    verdict: Verdict
    reasons: tuple[str, ...] = ()

    @property
    def allowed(self) -> bool:
        return self.verdict is Verdict.ALLOW


@dataclass(frozen=True)
class PolicyContext:
    action: ExternalAction
    settings: SystemSettings
    now: datetime
    company: Company | None = None
    approval: Approval | None = None
    expected_binding: ApprovalBinding | None = None
    destination_host: str | None = None
    submissions_today: int = 0
    tokens_used_today: int = 0
    tokens_requested: int = 0
    job_open: bool | None = None
    pending_human_challenge: bool = False
    extra_reasons: list[str] = field(default_factory=list)


def _deny(*reasons: str) -> Decision:
    return Decision(Verdict.DENY, tuple(reasons))


def _host_allowed(company: Company, host: str | None) -> bool:
    if not host:
        return False
    host = host.lower().rstrip(".")
    return any(host == d.lower() for d in company.allowed_destinations)


def evaluate(ctx: PolicyContext) -> Decision:
    s = ctx.settings
    if s.paused:
        return _deny("kill_switch_engaged")

    if ctx.action is ExternalAction.DISCOVERY_FETCH:
        if ctx.company is None:
            return _deny("unknown_company")
        if ctx.company.discovery_permission is not DiscoveryPermission.DOCUMENTED_PUBLIC_API:
            return _deny(f"discovery_not_permitted:{ctx.company.discovery_permission}")
        return Decision(Verdict.ALLOW)

    if ctx.action is ExternalAction.LLM_CALL:
        if ctx.tokens_used_today + ctx.tokens_requested > s.daily_token_budget:
            return _deny("daily_token_budget_exhausted")
        return Decision(Verdict.ALLOW)

    # Everything below touches an external portal on the owner's behalf.
    if s.mode is Mode.DISCOVERY_ONLY:
        return _deny("mode_discovery_only")

    if ctx.action is ExternalAction.ASSISTED_FILL:
        # ADR-0008: the owner is present, watches every field and clicks Submit. Allowed on the posting's own
        # site unless the company's automation permission is DENIED. Never a submission by the system.
        if ctx.company is None:
            return _deny("unknown_company")
        if ctx.company.application_automation_permission is AutomationPermission.DENIED:
            return _deny("automation_denied")
        if not ctx.destination_host:
            return _deny("destination_not_allowlisted")
        return Decision(Verdict.ALLOW)
    if ctx.company is None:
        return _deny("unknown_company")
    if ctx.company.application_automation_permission is not AutomationPermission.VERIFIED_ALLOWED:
        return _deny(f"automation_not_permitted:{ctx.company.application_automation_permission}")
    if not _host_allowed(ctx.company, ctx.destination_host):
        return _deny("destination_not_allowlisted")
    if ctx.pending_human_challenge:
        return _deny("pending_human_challenge")

    if ctx.action in (ExternalAction.CREATE_ACCOUNT, ExternalAction.FILL_DRAFT, ExternalAction.SUBMIT):
        approval_problem = _check_approval(ctx)
        if approval_problem:
            if ctx.approval is None:
                return Decision(Verdict.REQUIRE_APPROVAL, (approval_problem,))
            return _deny(approval_problem)

    if ctx.action is ExternalAction.SUBMIT:
        if ctx.job_open is not True:
            return _deny("job_not_confirmed_open")
        if ctx.submissions_today >= s.max_applications_per_day:
            return _deny("daily_application_limit_reached")

    return Decision(Verdict.ALLOW)


def _check_approval(ctx: PolicyContext) -> str | None:
    a, expected = ctx.approval, ctx.expected_binding
    if a is None:
        return "approval_required"
    if expected is None:
        return "no_expected_binding"
    if a.approved_by is not Actor.OWNER:
        return "approval_not_from_owner"
    if a.used_at is not None:
        return "approval_already_used"
    if ctx.now >= a.expires_at:
        return "approval_expired"
    if a.binding_digest != a.binding.digest():
        return "approval_tampered"
    if a.binding_digest != expected.digest():
        return "approval_binding_mismatch"
    if a.binding.allowed_operation is not ctx.action:
        return "approval_operation_mismatch"
    return None
