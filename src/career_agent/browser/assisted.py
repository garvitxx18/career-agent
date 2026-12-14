"""Assisted apply window (owner decision 2026-12-14, ADR-0008).

Opens a visible browser on the owner's Mac. As each page of the application appears, it fills the fields it
can answer from the profile and answer bank, outlines what is left for the owner, and watches for the
confirmation page. The owner does sign-in, CAPTCHAs, unanswered questions and the final Submit.

Rules:
  * Never clicks Submit, Next or any button; never types a password; never creates an account.
  * Fills only on the application's own site (allowed hosts) and only fields that are still empty; each field
    is filled at most once, so anything the owner types or clears is left alone.
  * Saved sign-ins live in a browser profile per site under ~/.career-agent/browser-profiles (owner-only).
"""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import BrowserContext, Page, async_playwright
from playwright.async_api import Error as PlaywrightError

from career_agent.browser.consent import ConsentResult, decline_cookies, page_blocked
from career_agent.browser.executor import CONFIRM_TEXT, fill_field
from career_agent.browser.inspect import filled_state, inspect_form
from career_agent.browser.llm_answer import DraftedAnswer
from career_agent.browser.mapping import AUTO_SOURCES, AnswerSource, FieldPlan, KeyMatcher, build_plan
from career_agent.browser.navigate import Chooser, find_route, take_step
from career_agent.browser.schema import Blocker, FieldKind, FormField
from career_agent.domain.answers import AnswerBank
from career_agent.domain.profile import CandidateProfile

_BANNER = r"""
([filled, needYou, done, note]) => {
  let b = document.getElementById('__career_agent_banner');
  if (!b) {
    b = document.createElement('div'); b.id = '__career_agent_banner';
    b.style.cssText = 'position:fixed;bottom:12px;right:12px;z-index:2147483647;padding:10px 14px;' +
      'border-radius:8px;font:13px -apple-system,system-ui,sans-serif;background:#1f2937;color:#fff;' +
      'box-shadow:0 4px 14px rgba(0,0,0,.3);max-width:320px';
    document.documentElement.appendChild(b);
  }
  b.textContent = done ? 'Career Agent: recorded as submitted. You can close this window.'
    : (note ? note + ' ' : '') + 'Career Agent filled ' + filled + ' field(s) (blue = drafted by Gemini from ' +
      'your profile: read them). Orange = ' + needYou + ' for you. Check everything, then you click Submit.';
}
"""
_OUTLINE = r"""
(items) => { for (const [key, color] of items) {
  const els = document.querySelectorAll(key); if (!els.length) continue;
  const box = els.length > 1 ? (els[0].closest('fieldset,[role=radiogroup],[role=group]') || els[0]) : els[0];
  const t = (box.type === 'file' && box.closest('label,div')) || box;
  t.style.outline = '2px solid ' + color; t.style.outlineOffset = '2px';
} }
"""


MAX_TRIES = 3
_FORM_LABEL = re.compile(r"name|e ?mail|resume|\bcv\b|phone", re.I)
MAX_NAV_STEPS = 3  # clicks/redirects the window may make to reach the form
_GH_POSTING = re.compile(r"^https://(job-boards(?:\.eu)?\.greenhouse\.io)/([^/?#]+)/jobs/(\d+)")


def embed_form_url(url: str) -> tuple[str, str | None]:
    """Greenhouse postings: open the application form itself first (fallback: the posting page)."""
    m = _GH_POSTING.match(url)
    if not m:
        return url, None
    host, tenant, job_id = m.groups()
    return f"https://{host}/embed/job_app?for={tenant}&token={job_id}", url


@dataclass
class AssistedOutcome:
    status: str  # CONFIRMED | CLOSED_UNCONFIRMED | TIMED_OUT | STOPPED
    evidence: dict[str, str] = field(default_factory=dict)
    filled: int = 0
    pages_seen: int = 0
    left_for_owner: list[str] = field(default_factory=list)  # labels of required fields not filled by us
    fill_problems: list[str] = field(default_factory=list)
    consent_declined: int = 0  # cookie banners answered with "reject / necessary only"
    drafted: list[str] = field(default_factory=list)  # labels Gemini answered from profile facts (owner checks)
    navigation: list[str] = field(default_factory=list)  # how the window reached the form, e.g. "apply_button"


def host_allowed(url: str, allowed: frozenset[str]) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return bool(host) and any(host == h or host.endswith("." + h) for h in allowed)


def profile_dir(root: Path, url: str) -> Path:
    """One saved browser profile per site, so sign-ins persist but never mix between employers."""
    host = re.sub(r"[^a-z0-9.-]", "_", (urlsplit(url).hostname or "unknown").lower())
    path = root / host
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


class AssistedSession:
    def __init__(
        self,
        url: str,
        allowed_hosts: frozenset[str],
        profile: CandidateProfile,
        bank: AnswerBank | None,
        resume: Path | None,
        resume_sha256: str | None,
        job_country: str | None,
        company_name: str | None,
        profiles_root: Path,
        today: date,
        headless: bool = False,
        poll_seconds: float = 1.5,
        max_minutes: float = 45,
        confirm_linger_seconds: float = 120,
        should_stop: Callable[[], bool] = lambda: False,
        key_matcher: KeyMatcher | None = None,
        drafter: Callable[[FormField], DraftedAnswer | None] | None = None,
        nav_chooser: Chooser | None = None,
    ) -> None:
        self._nav_chooser = nav_chooser
        self._nav_steps = 0
        self._no_form_seen: dict[str, int] = {}
        self._fallback_url: str | None = None
        self._key_matcher = key_matcher
        self._drafter = drafter
        self.url = url
        self.allowed = allowed_hosts
        self._profile = profile
        self._bank = bank
        self._resume = resume
        self._resume_sha = resume_sha256
        self._country = job_country
        self._company = company_name
        self._root = profiles_root
        self._today = today
        self._headless = headless
        self._poll = poll_seconds
        self._max = max_minutes
        self._linger = confirm_linger_seconds
        self._should_stop = should_stop
        self._done: set[tuple[str, str]] = set()  # (label, selector) filled successfully: never touched again
        self._attempts: dict[tuple[str, str], int] = {}  # failed tries per field (retried while still empty)
        self._consent_clicks: dict[str, int] = {}  # per page URL: at most 2 reject clicks
        self.outcome = AssistedOutcome("STOPPED")
        self.context: BrowserContext | None = None  # exposed for tests and for the dashboard to close

    async def run(self) -> AssistedOutcome:
        if not host_allowed(self.url, self.allowed):
            self.outcome.status = "STOPPED"
            self.outcome.fill_problems.append("start_url_not_allowed")
            return self.outcome
        async with async_playwright() as pw:
            ctx = await pw.chromium.launch_persistent_context(
                str(profile_dir(self._root, self.url)),
                headless=self._headless,
                channel=os.environ.get("CA_BROWSER_CHANNEL") or None,
                accept_downloads=False,
                locale="en-IN",
                timezone_id="Asia/Kolkata",
                viewport=None if not self._headless else {"width": 1280, "height": 900},
            )
            self.context = ctx
            try:
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                start, self._fallback_url = embed_form_url(self.url)
                await page.goto(start, wait_until="domcontentloaded", timeout=45_000)
                await self._watch(ctx)
            finally:
                try:
                    await ctx.close()
                except PlaywrightError:
                    pass
        return self.outcome

    async def _watch(self, ctx: BrowserContext) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._max * 60
        last_url = ""
        while True:
            if self._should_stop():
                self.outcome.status = "STOPPED"
                return
            if loop.time() > deadline:
                self.outcome.status = "TIMED_OUT"
                return
            pages = [p for p in ctx.pages if not p.is_closed()]
            if not pages:
                self.outcome.status = "CLOSED_UNCONFIRMED"
                return
            page = pages[-1]
            try:
                if page.url != last_url:
                    last_url = page.url
                    self.outcome.pages_seen += 1
                if host_allowed(page.url, self.allowed):
                    if await self._confirmed(page):
                        await self._after_confirmation(ctx, page)
                        return
                    await self._fill_page(page)
            except PlaywrightError:
                pass  # navigation in progress or window closing: try again next tick
            await asyncio.sleep(self._poll)

    async def _confirmed(self, page: Page) -> bool:
        text: str = await page.evaluate("() => document.body ? document.body.innerText.slice(0, 20000) : ''")
        m = CONFIRM_TEXT.search(text)
        if not m:
            return False
        self.outcome.status = "CONFIRMED"
        parts = urlsplit(page.url)
        self.outcome.evidence = {"confirmation_page": f"{parts.netloc}{parts.path}", "phrase": m.group(0)[:120]}
        return True

    async def _after_confirmation(self, ctx: BrowserContext, page: Page) -> None:
        try:
            await page.evaluate(_BANNER, [self.outcome.filled, 0, True, ""])
        except PlaywrightError:
            return
        loop = asyncio.get_running_loop()
        end = loop.time() + self._linger  # leave the confirmation visible a while, or until closed
        while loop.time() < end and any(not p.is_closed() for p in ctx.pages) and not self._should_stop():
            await asyncio.sleep(1)

    async def _fill_page(self, page: Page) -> None:
        note = await self._handle_consent(page)
        schema = await inspect_form(page)
        form_like = any(
            f.required or _FORM_LABEL.search(f.label) or f.kind is FieldKind.PASSWORD for f in schema.fields
        )
        if Blocker.IFRAME_FORM in schema.blockers or not form_like:  # a job page, not the form (or sign-in)
            moved = await self._navigate(page)
            if not moved and note:
                await page.evaluate(_BANNER, [self.outcome.filled, 0, False, note])
            return
        if await page_blocked(page, [f.key for f in schema.fields]):
            # A pop-up covers the form: wait (no attempts used up) and tell the owner what is in the way.
            await page.evaluate(
                _BANNER,
                [self.outcome.filled, 0, False, note or "A pop-up is covering the form: close it and I'll continue."],
            )
            return
        plan = await asyncio.to_thread(
            build_plan,
            schema,
            self._profile,
            self._country,
            self._today,
            self._resume_sha,
            self._bank,
            self._company,
            self._key_matcher,
        )
        state = {s["key"]: s for s in await filled_state(page, [f.key for f in schema.fields])}
        outlines: list[list[str]] = []
        need_you = 0
        for planned in plan.fields:
            p = await self._maybe_draft(planned, schema.field(planned.key))
            ident = (p.label, p.key)
            is_filled = bool(state.get(p.key, {}).get("filled"))
            tries = self._attempts.get(ident, 0)
            fillable = p.source in AUTO_SOURCES or p.source is AnswerSource.LLM_DRAFT
            if fillable and ident not in self._done and not is_filled and tries < MAX_TRIES:
                try:
                    await fill_field(page, p, self._resume, timeout_ms=2_000)
                    self._done.add(ident)  # filled once: anything the owner changes later is left alone
                    self.outcome.filled += 1
                    drafted = p.source is AnswerSource.LLM_DRAFT
                    if drafted and p.label not in self.outcome.drafted:
                        self.outcome.drafted.append(p.label)
                    outlines.append([p.key, "#2563eb" if drafted else "#2e7d32"])
                except (PlaywrightError, ValueError) as exc:
                    self._attempts[ident] = tries + 1  # retried on later passes while it stays empty
                    if tries + 1 >= MAX_TRIES:
                        self.outcome.fill_problems.append(f"{p.label[:60]}: {type(exc).__name__}")
                    outlines.append([p.key, "#f57c00"])
            elif not is_filled and (not fillable or tries >= MAX_TRIES) and p.required:
                need_you += 1
                outlines.append(
                    [
                        p.key,
                        "#d32f2f"
                        if p.source in (AnswerSource.MANUAL_SENSITIVE, AnswerSource.MANUAL_DECLARATION)
                        else "#f57c00",
                    ]
                )
                if p.label not in self.outcome.left_for_owner:
                    self.outcome.left_for_owner.append(p.label)
        if outlines:
            await page.evaluate(_OUTLINE, outlines)
        await page.evaluate(_BANNER, [self.outcome.filled, need_you, False, note])

    async def _navigate(self, page: Page) -> bool:
        """No form here: after two quiet passes, take one validated step towards the application form."""
        seen = self._no_form_seen.get(page.url, 0) + 1
        self._no_form_seen[page.url] = seen
        if seen < 2 or self._nav_steps >= MAX_NAV_STEPS or await page_blocked(page, []):
            return False
        if self._fallback_url and page.url.split("#")[0] != self._fallback_url and "embed/job_app" in page.url:
            target, self._fallback_url = self._fallback_url, None
            self._nav_steps += 1
            self.outcome.navigation.append("posting_page")
            await page.goto(target, wait_until="domcontentloaded", timeout=30_000)
            return True
        step = await find_route(page, self.allowed, self._nav_chooser)
        if step is None:
            await page.evaluate(
                _BANNER,
                [self.outcome.filled, 0, False, "I can't see the application form here: open it and I'll fill it."],
            )
            return False
        self._nav_steps += 1
        self.outcome.navigation.append(step.via)
        await take_step(page, step)
        return True

    async def _maybe_draft(self, p: FieldPlan, f: FormField | None) -> FieldPlan:
        """No saved answer for a required question: ask Gemini for a facts-only draft (cached per question)."""
        if self._drafter is None or f is None or p.source is not AnswerSource.MISSING or not p.required:
            return p
        if (p.label, p.key) in self._done:
            return p
        draft = await asyncio.to_thread(self._drafter, f)
        if draft is None:
            return p
        return FieldPlan(
            p.key,
            p.label,
            p.kind,
            p.required,
            AnswerSource.LLM_DRAFT,
            draft.value,
            "gemini:" + ",".join(draft.fact_ids),
        )

    async def _handle_consent(self, page: Page) -> str:
        """Reject non-essential cookies when a banner offers it; never accept. Returns a note for the owner."""
        clicks = self._consent_clicks.get(page.url, 0)
        if clicks >= 2:
            return ""
        result = await decline_cookies(page)
        if result is ConsentResult.DECLINED:
            self._consent_clicks[page.url] = clicks + 1
            self.outcome.consent_declined += 1
            return ""
        if result is ConsentResult.ACCEPT_ONLY:
            return "Cookie banner offers only 'Accept': close it yourself (I never accept cookies for you)."
        return ""
