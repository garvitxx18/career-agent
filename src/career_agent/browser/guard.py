"""Network guard for every browser context (charter §6, §12).

Modes:
  READ_ONLY  - page may load (GET from any host, so CDN assets work); every write (POST/PUT/PATCH/DELETE)
               is aborted; navigation of the main frame off the allowed hosts is aborted.
  DRY_RUN    - same as READ_ONLY. Fields may be typed locally, but nothing can be sent.
  SUBMIT     - writes are allowed, but only to the allowed hosts, and only while `arm_submit()` is active.
Service workers are blocked at context level so they cannot bypass routing.
Redirects followed inside the browser are not re-routed by Playwright, so `check_page` must be called
on the landed URL before any typing or submitting (the executor does this).
Recorded events hold host + kind only (never full URLs, which can carry query data).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from urllib.parse import urlsplit

from playwright.async_api import BrowserContext, Request, Route

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class GuardMode(StrEnum):
    READ_ONLY = "READ_ONLY"
    DRY_RUN = "DRY_RUN"
    SUBMIT = "SUBMIT"


@dataclass
class GuardEvent:
    kind: str  # blocked_write | blocked_navigation | blocked_scheme | allowed_write
    host: str
    method: str


@dataclass
class NetworkGuard:
    allowed_hosts: frozenset[str]
    mode: GuardMode = GuardMode.READ_ONLY
    events: list[GuardEvent] = field(default_factory=list)
    _armed: bool = False

    async def attach(self, context: BrowserContext) -> None:
        await context.route("**/*", self._handle)

    def arm_submit(self) -> None:
        if self.mode is not GuardMode.SUBMIT:
            raise PermissionError("guard is not in SUBMIT mode")
        self._armed = True

    def disarm(self) -> None:
        self._armed = False

    def check_page(self, url: str) -> bool:
        """Browser-followed redirects bypass request routing, so callers verify the landed page too."""
        parts = urlsplit(url)
        if parts.scheme in ("about",) or parts.netloc.lower() in self.allowed_hosts:
            return True
        self.events.append(GuardEvent("blocked_navigation", parts.netloc.lower(), "GET"))
        return False

    def blocked(self, kind: str | None = None) -> list[GuardEvent]:
        return [e for e in self.events if e.kind.startswith("blocked") and (kind is None or e.kind == kind)]

    async def _handle(self, route: Route, request: Request) -> None:
        parts = urlsplit(request.url)
        host, method = parts.netloc.lower(), request.method.upper()
        if parts.scheme not in ("http", "https", "data", "blob"):
            self.events.append(GuardEvent("blocked_scheme", parts.scheme, method))
            await route.abort("blockedbyclient")
            return
        if request.is_navigation_request() and request.frame.parent_frame is None and host not in self.allowed_hosts:
            self.events.append(GuardEvent("blocked_navigation", host, method))
            await route.abort("blockedbyclient")
            return
        if method not in SAFE_METHODS:
            ok = self.mode is GuardMode.SUBMIT and self._armed and host in self.allowed_hosts
            self.events.append(GuardEvent("allowed_write" if ok else "blocked_write", host, method))
            if not ok:
                await route.abort("blockedbyclient")
                return
        await route.continue_()
