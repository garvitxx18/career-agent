"""Deterministic form executor: inspect -> plan -> fill draft -> validate -> (approved) submit.

The executor never decides to submit. `submit()` requires an approval bound to the exact plan digest,
re-checks the kill switch/policy at execution time, and refuses a second attempt in the same run.
After the click, anything other than a clear confirmation is SUBMISSION_UNKNOWN (never retried).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page
from playwright.async_api import TimeoutError as PlaywrightTimeout

from career_agent.browser.guard import GuardMode, NetworkGuard
from career_agent.browser.inspect import filled_state, inspect_form
from career_agent.browser.mapping import (
    AUTO_SOURCES,
    DECLINE_OPTION,
    DECLINE_VALUE,
    FieldPlan,
    FillPlan,
    KeyMatcher,
    build_plan,
)
from career_agent.browser.schema import Blocker, FieldKind, FormSchema
from career_agent.domain.answers import AnswerBank
from career_agent.domain.enums import AdapterStatus
from career_agent.domain.profile import CandidateProfile

CONFIRM_TEXT = re.compile(
    r"(thank(?:s| you) for (?:applying|your application)|application (?:has been |was )?(?:submitted|received)|"
    r"we(?:'ve| have) received your application)",
    re.I,
)
MAX_STEPS = 6
MAX_REVEAL_PASSES = 3


@dataclass
class DraftResult:
    status: AdapterStatus
    plan: FillPlan
    steps: list[FormSchema]
    problems: list[str] = field(default_factory=list)
    reason: str = ""


@dataclass(frozen=True)
class SubmitApproval:
    approval_id: str
    plan_digest: str
    expires_at: datetime


@dataclass(frozen=True)
class SubmissionResult:
    status: AdapterStatus
    reason: str
    evidence: dict[str, str] = field(default_factory=dict)


class FormExecutor:
    def __init__(
        self,
        page: Page,
        guard: NetworkGuard,
        profile: CandidateProfile,
        resume: Path | None,
        resume_sha256: str | None,
        job_country: str | None,
        today: date,
        bank: AnswerBank | None = None,
        company_name: str | None = None,
        matcher: KeyMatcher | None = None,
    ) -> None:
        self._bank = bank
        self._company = company_name
        self._matcher = matcher
        self._page = page
        self._guard = guard
        self._profile = profile
        self._resume = resume
        self._resume_sha = resume_sha256
        self._country = job_country
        self._today = today
        self._planned: dict[str, FieldPlan] = {}
        self._last: FormSchema | None = None
        self._submitted = False
        self._moved = False

    # --------------------------------------------------------------- draft

    async def open(self, url: str) -> FormSchema | None:
        try:
            await self._page.goto(url, wait_until="domcontentloaded", timeout=30_000)
        except PlaywrightError:
            return None  # blocked navigation or network failure; caller inspects guard events
        if not self._guard.check_page(self._page.url):
            await self._page.goto("about:blank")
            return None
        self._moved = urlsplit(self._page.url).path.rstrip("/") != urlsplit(url).path.rstrip("/")
        await self._page.wait_for_load_state("networkidle", timeout=15_000)
        return await inspect_form(self._page)

    async def draft(self, url: str, fill: bool = True) -> DraftResult:
        """Open the form and walk its steps. fill=False inspects only (no typing, no clicks)."""
        schema = await self.open(url)
        steps: list[FormSchema] = []
        if schema is None:
            kind = "blocked_navigation" if self._guard.blocked("blocked_navigation") else "load_failed"
            status = (
                AdapterStatus.POLICY_BLOCKED if kind == "blocked_navigation" else AdapterStatus.RETRYABLE_READ_ERROR
            )
            return DraftResult(status, self._plan(), steps, reason=kind)
        problems: list[str] = []
        for _ in range(MAX_STEPS):
            steps.append(schema)
            self._add_plans(schema)  # planning is local; lets an inspection report fields even behind a CAPTCHA
            if Blocker.CAPTCHA in schema.blockers:
                return DraftResult(AdapterStatus.HUMAN_ACTION_REQUIRED, self._plan(), steps, problems, "captcha")
            if Blocker.LOGIN_REQUIRED in schema.blockers:
                return DraftResult(AdapterStatus.AUTH_REQUIRED, self._plan(), steps, problems, "login_required")
            if Blocker.NO_FORM in schema.blockers or Blocker.IFRAME_FORM in schema.blockers:
                closed = self._moved and Blocker.NO_FORM in schema.blockers
                reason = "job_closed_or_moved" if closed else schema.blockers[0].lower()
                return DraftResult(AdapterStatus.UNSUPPORTED, self._plan(), steps, problems, reason)
            if not fill:
                break
            for _pass in range(MAX_REVEAL_PASSES):  # conditional fields appear after answers
                problems += await self._fill_new(schema)
                again = await inspect_form(self._page)
                if {f.key for f in again.fields} <= set(self._planned):
                    schema = again
                    break
                schema = again
                self._add_plans(schema)
            if schema.submit_label or not schema.has_next:
                break
            try:
                await self._page.get_by_role(
                    "button", name=re.compile(r"^(next|continue|save and continue)", re.I)
                ).first.click(timeout=5_000)
                await self._page.wait_for_load_state("networkidle", timeout=10_000)
            except PlaywrightError:
                problems.append("next_step_failed")
                break
            if not self._guard.check_page(self._page.url):
                return DraftResult(AdapterStatus.POLICY_BLOCKED, self._plan(), steps, problems, "blocked_navigation")
            schema = await inspect_form(self._page)
        self._last = schema
        plan = self._plan()
        if not fill:  # inspection only: the form is readable; plan.needs_owner lists the open questions
            return DraftResult(AdapterStatus.SUPPORTED, plan, steps, problems, "inspected")
        if problems:
            return DraftResult(AdapterStatus.PORTAL_CHANGED, plan, steps, problems, "fill_problems")
        if plan.needs_owner:
            return DraftResult(AdapterStatus.HUMAN_ACTION_REQUIRED, plan, steps, problems, "owner_answers_needed")
        return DraftResult(AdapterStatus.SUPPORTED, plan, steps, problems, "draft_ready")

    def _add_plans(self, schema: FormSchema) -> None:
        fresh = [f for f in schema.fields if f.key not in self._planned]
        if fresh:
            part = build_plan(
                schema.model_copy(update={"fields": fresh}),
                self._profile,
                self._country,
                self._today,
                self._resume_sha,
                self._bank,
                self._company,
                self._matcher,
            )
            self._planned.update({p.key: p for p in part.fields})

    def _plan(self) -> FillPlan:
        url = self._last.url if self._last else self._page.url.split("?")[0]
        return FillPlan(url, tuple(self._planned.values()), self._resume_sha)

    async def _fill_new(self, schema: FormSchema) -> list[str]:
        if not self._guard.check_page(self._page.url):
            return ["left_allowed_host"]
        problems = []
        state = {s["key"]: s for s in await filled_state(self._page, [f.key for f in schema.fields])}
        for f in schema.fields:
            p = self._planned[f.key]
            if p.source not in AUTO_SOURCES or state.get(f.key, {}).get("filled"):
                continue
            try:
                await self._fill_one(p)
            except (PlaywrightError, ValueError) as exc:
                problems.append(f"{p.label[:60]}: {type(exc).__name__}")
        return problems

    async def _fill_one(self, p: FieldPlan) -> None:
        await fill_field(self._page, p, self._resume)

    # ------------------------------------------------------------ validate

    async def validate(self) -> list[str]:
        """Problems that block submission. Booleans read from the page; no values."""
        plan = self._plan()
        problems = [f"needs_owner:{p.label[:60]}" for p in plan.needs_owner]
        keys = [p.key for p in plan.fields]
        for s, p in zip(await filled_state(self._page, keys), plan.fields, strict=True):
            if not s["present"]:
                continue  # field from an earlier step or hidden by a condition
            if p.required and not s["filled"]:
                problems.append(f"required_empty:{p.label[:60]}")
            elif s["filled"] and not s["valid"]:
                problems.append(f"invalid:{p.label[:60]}")
        return problems

    # -------------------------------------------------------------- submit

    async def submit(
        self, approval: SubmitApproval, is_allowed: Callable[[], bool], now: datetime, confirm_timeout_ms: int = 20_000
    ) -> SubmissionResult:
        if self._submitted:
            return SubmissionResult(AdapterStatus.POLICY_BLOCKED, "already_attempted_reconcile_first")
        plan = self._plan()
        if approval.plan_digest != plan.digest():
            return SubmissionResult(AdapterStatus.POLICY_BLOCKED, "approval_does_not_match_plan")
        if now >= approval.expires_at:
            return SubmissionResult(AdapterStatus.POLICY_BLOCKED, "approval_expired")
        if not is_allowed():
            return SubmissionResult(AdapterStatus.POLICY_BLOCKED, "policy_or_kill_switch")
        if not self._guard.check_page(self._page.url):
            return SubmissionResult(AdapterStatus.POLICY_BLOCKED, "left_allowed_host")
        if self._guard.mode is not GuardMode.SUBMIT:
            return SubmissionResult(AdapterStatus.POLICY_BLOCKED, "guard_not_in_submit_mode")
        if problems := await self.validate():
            return SubmissionResult(AdapterStatus.HUMAN_ACTION_REQUIRED, "validation_failed:" + ";".join(problems))
        button = self._page.get_by_role("button", name=re.compile(r"^(submit|apply|send)|submit application", re.I))
        if await button.count() == 0:
            button = self._page.locator("input[type=submit]")
        if await button.count() == 0:
            return SubmissionResult(AdapterStatus.PORTAL_CHANGED, "submit_control_not_found")

        self._submitted = True  # from here on, never retry in this run
        self._guard.arm_submit()
        try:
            await button.first.click(timeout=5_000)
            await self._page.wait_for_function(
                "(re) => new RegExp(re, 'i').test(document.body ? document.body.innerText : '')",
                arg=CONFIRM_TEXT.pattern,
                timeout=confirm_timeout_ms,
            )
        except (PlaywrightTimeout, PlaywrightError) as exc:
            return SubmissionResult(AdapterStatus.SUBMISSION_UNKNOWN, f"no_confirmation:{type(exc).__name__}")
        finally:
            self._guard.disarm()
        text = await self._page.inner_text("body")
        m = CONFIRM_TEXT.search(text)
        return SubmissionResult(
            AdapterStatus.CONFIRMED,
            "confirmation_text",
            {"final_url": self._page.url.split("?")[0], "phrase": m.group(0) if m else ""},
        )


class LeftAllowedSite(Exception):
    """The page moved to another site between the check and the fill: nothing was typed there."""


def host_allowed(url: str, allowed: frozenset[str]) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return bool(host) and any(host == h or host.endswith("." + h) for h in allowed)


async def fill_field(
    page: Page, p: FieldPlan, resume: Path | None, timeout_ms: int = 5_000, allowed: frozenset[str] | None = None
) -> None:
    """Fill one planned field. Shared by the executor and the assisted window. Never clicks submit.

    Works on element handles taken after the site check: a handle belongs to that one document, so if the page
    navigates away (even to another site) mid-fill, the action fails instead of typing into the new page.
    """

    def check_site() -> None:
        if allowed is not None and not host_allowed(page.url, allowed):
            raise LeftAllowedSite(urlsplit(page.url).hostname or "")

    check_site()
    handles = await page.locator(p.key).element_handles()
    if not handles:
        raise ValueError("field not found")
    check_site()  # the handles now pin this document
    h = handles[0]
    if p.kind is FieldKind.FILE:
        if resume is None:
            raise ValueError("no resume artifact")
        await h.set_input_files(str(resume), timeout=timeout_ms)
    elif p.kind is FieldKind.SELECT:
        await h.select_option(label=p.value, timeout=timeout_ms)
    elif p.kind is FieldKind.RADIO:
        want = (p.value or "").strip().lower()
        for rh in handles:
            text: str = await rh.evaluate(
                "e => ((e.labels && e.labels[0] ? e.labels[0].textContent : e.value) || '')"
                ".replace(/\\s+/g, ' ').trim().toLowerCase()"
            )
            if text == want:
                await rh.check(timeout=timeout_ms)
                break
        else:
            raise ValueError("radio option not found")
    elif p.kind is FieldKind.CHECKBOX:
        if (p.value or "").lower() in ("yes", "true", "checked"):
            await h.check(timeout=timeout_ms)
    elif p.kind is FieldKind.COMBOBOX:
        is_input = await h.evaluate("e => e.tagName === 'INPUT'")
        await h.click(timeout=timeout_ms)
        if is_input:
            await h.fill(p.value or "", timeout=timeout_ms)  # typing filters the list
        # a button-style dropdown (Workday) just opens its list: nothing is typed into it
        opt = page.get_by_role("option", name=p.value or "", exact=True)
        if await opt.count() == 0 and p.value:
            # "India" vs "India +91" (phone-country pickers): accept an option that starts with the value
            opt = page.get_by_role("option", name=re.compile(rf"^{re.escape(p.value)}\b", re.I))
            if await opt.count() != 1:
                opt = page.get_by_role("option", name=p.value, exact=True)
        if await opt.count() == 0 and DECLINE_VALUE.search(p.value or ""):
            # "Decline to self-identify": open the full list and pick this form's decline wording
            if is_input:
                await h.fill("", timeout=timeout_ms)
                await h.press("ArrowDown")
            opt = page.get_by_role("option", name=DECLINE_OPTION)
        if await opt.count() == 0:
            await page.keyboard.press("Escape")
            if is_input:
                await h.fill("", timeout=timeout_ms)  # leave no half-typed text behind
            raise ValueError("combobox option not found")
        option = await opt.first.element_handle(timeout=timeout_ms)
        check_site()
        if not await h.evaluate("(e, o) => e.ownerDocument === o.ownerDocument", option):
            raise LeftAllowedSite("option_on_another_page")
        await option.click(timeout=timeout_ms)
    else:
        await h.fill(p.value or "", timeout=timeout_ms)
