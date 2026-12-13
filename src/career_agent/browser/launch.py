"""Launch an isolated Chromium: fresh context per portal tenant, no shared cookies, no traces by default."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from playwright.async_api import Browser, BrowserContext, Playwright, async_playwright

from career_agent.browser.guard import NetworkGuard


async def launch_browser(pw: Playwright, headless: bool = True, slow_mo: float = 0) -> Browser:
    """Bundled Playwright Chromium, or a channel from CA_BROWSER_CHANNEL (e.g. 'chrome') if set."""
    channel = os.environ.get("CA_BROWSER_CHANNEL") or None
    return await pw.chromium.launch(headless=headless, channel=channel, slow_mo=slow_mo)


@asynccontextmanager
async def guarded_context(
    browser: Browser, guard: NetworkGuard, storage_state: str | None = None
) -> AsyncIterator[BrowserContext]:
    ctx = await browser.new_context(
        service_workers="block",  # SWs could bypass request routing
        accept_downloads=False,
        storage_state=storage_state,
        locale="en-IN",
        timezone_id="Asia/Kolkata",
    )
    await guard.attach(ctx)
    try:
        yield ctx
    finally:
        await ctx.close()


@asynccontextmanager
async def browser_session(headless: bool = True, slow_mo: float = 0) -> AsyncIterator[Browser]:
    async with async_playwright() as pw:
        browser = await launch_browser(pw, headless=headless, slow_mo=slow_mo)
        try:
            yield browser
        finally:
            await browser.close()
