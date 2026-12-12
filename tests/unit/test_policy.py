from datetime import UTC, datetime, timedelta

import pytest

from career_agent.domain.enums import (
    Actor,
    AutomationPermission,
    DiscoveryPermission,
    ExternalAction,
    Mode,
)
from career_agent.domain.models import Approval, ApprovalBinding, Company, SystemSettings
from career_agent.policy.engine import PolicyContext, Verdict, evaluate

NOW = datetime(2026, 12, 13, 6, 0, tzinfo=UTC)


def company(**kw):
    base = dict(
        company_id="acme",
        name="Acme",
        official_domain="acme.example",
        allowed_destinations=["job-boards.greenhouse.io"],
        discovery_permission=DiscoveryPermission.DOCUMENTED_PUBLIC_API,
        application_automation_permission=AutomationPermission.VERIFIED_ALLOWED,
    )
    base.update(kw)
    return Company(**base)


def binding(**kw):
    base = dict(
        application_id="app_1",
        requisition_id="R1",
        job_snapshot_hash="j",
        profile_version=1,
        answer_set_hash="a",
        resume_sha256="r",
        destination_host="job-boards.greenhouse.io",
        adapter_version="gh-1",
        policy_version="policy-v1",
        allowed_operation=ExternalAction.SUBMIT,
    )
    base.update(kw)
    return ApprovalBinding(**base)


def approval(b=None, **kw):
    b = b or binding()
    base = dict(
        approval_id="apr_1",
        binding=b,
        binding_digest=b.digest(),
        approved_by=Actor.OWNER,
        created_at=NOW,
        expires_at=NOW + timedelta(hours=24),
    )
    base.update(kw)
    return Approval(**base)


ASSISTED = SystemSettings(mode=Mode.ASSISTED, max_applications_per_day=3)


def submit_ctx(**kw):
    base = dict(
        action=ExternalAction.SUBMIT,
        settings=ASSISTED,
        now=NOW,
        company=company(),
        approval=approval(),
        expected_binding=binding(),
        destination_host="job-boards.greenhouse.io",
        job_open=True,
    )
    base.update(kw)
    return PolicyContext(**base)


def test_fully_valid_submit_is_allowed():
    assert evaluate(submit_ctx()).verdict is Verdict.ALLOW


def test_defaults_deny_everything_external():
    d = evaluate(submit_ctx(settings=SystemSettings()))
    assert d.verdict is Verdict.DENY and "mode_discovery_only" in d.reasons


def test_default_daily_limit_is_zero():
    assert SystemSettings().max_applications_per_day == 0
    d = evaluate(submit_ctx(settings=SystemSettings(mode=Mode.ASSISTED)))
    assert "daily_application_limit_reached" in d.reasons


@pytest.mark.parametrize("action", list(ExternalAction))
def test_kill_switch_blocks_every_action(action):
    s = ASSISTED.model_copy(update={"paused": True})
    d = evaluate(submit_ctx(action=action, settings=s))
    assert d.verdict is Verdict.DENY and d.reasons == ("kill_switch_engaged",)


@pytest.mark.parametrize("perm", [AutomationPermission.UNKNOWN, AutomationPermission.DENIED])
def test_unknown_or_denied_portal_never_automated(perm):
    d = evaluate(submit_ctx(company=company(application_automation_permission=perm)))
    assert d.verdict is Verdict.DENY


@pytest.mark.parametrize(
    "perm",
    [
        DiscoveryPermission.UNKNOWN,
        DiscoveryPermission.ROBOTS_DISALLOWED,
        DiscoveryPermission.PUBLIC_PAGES_ONLY,
    ],
)
def test_discovery_only_on_documented_api(perm):
    d = evaluate(
        PolicyContext(
            action=ExternalAction.DISCOVERY_FETCH,
            settings=SystemSettings(),
            now=NOW,
            company=company(discovery_permission=perm),
        )
    )
    assert d.verdict is Verdict.DENY


def test_destination_must_be_allowlisted():
    d = evaluate(submit_ctx(destination_host="evil.example"))
    assert "destination_not_allowlisted" in d.reasons


def test_missing_approval_requires_approval():
    d = evaluate(submit_ctx(approval=None))
    assert d.verdict is Verdict.REQUIRE_APPROVAL


@pytest.mark.parametrize(
    "mutation,reason",
    [
        ({"used_at": NOW}, "approval_already_used"),
        ({"expires_at": NOW}, "approval_expired"),
        ({"approved_by": Actor.MODEL}, "approval_not_from_owner"),
        ({"binding_digest": "forged"}, "approval_tampered"),
    ],
)
def test_bad_approvals_denied(mutation, reason):
    d = evaluate(submit_ctx(approval=approval(**mutation)))
    assert d.verdict is Verdict.DENY and reason in d.reasons


@pytest.mark.parametrize(
    "field,value",
    [
        ("resume_sha256", "other"),
        ("answer_set_hash", "other"),
        ("profile_version", 2),
        ("destination_host", "other.example"),
        ("job_snapshot_hash", "changed"),
        ("adapter_version", "gh-2"),
    ],
)
def test_material_change_invalidates_approval(field, value):
    d = evaluate(submit_ctx(expected_binding=binding(**{field: value})))
    assert "approval_binding_mismatch" in d.reasons


def test_approval_for_draft_cannot_submit():
    b = binding(allowed_operation=ExternalAction.FILL_DRAFT)
    d = evaluate(submit_ctx(approval=approval(b), expected_binding=b))
    assert "approval_operation_mismatch" in d.reasons


def test_closed_or_unverified_job_blocks_submit():
    assert "job_not_confirmed_open" in evaluate(submit_ctx(job_open=None)).reasons
    assert "job_not_confirmed_open" in evaluate(submit_ctx(job_open=False)).reasons


def test_pending_human_challenge_blocks():
    assert "pending_human_challenge" in evaluate(submit_ctx(pending_human_challenge=True)).reasons


def test_token_budget():
    ctx = PolicyContext(
        action=ExternalAction.LLM_CALL,
        settings=SystemSettings(daily_token_budget=1000),
        now=NOW,
        tokens_used_today=900,
        tokens_requested=200,
    )
    assert "daily_token_budget_exhausted" in evaluate(ctx).reasons
