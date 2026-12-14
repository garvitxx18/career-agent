"""Cookie / consent banners and blocking pop-ups in the assisted window.

Rule (owner request 2026-12-14; privacy default): the agent clicks ONLY the privacy-preserving choice
("Reject all", "Decline", "Necessary only"...). It never clicks Accept/Agree/Allow. If a banner offers only an
accept-style button, the owner closes it. Fixed rules and fixed JavaScript only: no model decides what to click.
"""

from __future__ import annotations

from enum import StrEnum

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Page

# Reject/decline buttons of common consent tools (OneTrust, Cookiebot, Didomi, Osano, Usercentrics, TrustArc,
# Cookie Consent, Termly, Complianz, Iubenda).
KNOWN_REJECT = (
    "#onetrust-reject-all-handler",
    "#CybotCookiebotDialogBodyButtonDecline",
    "#didomi-notice-disagree-button",
    ".osano-cm-denyAll",
    "button[data-testid='uc-deny-all-button']",
    "#truste-consent-required",
    ".cc-deny",
    "#termly-code-snippet-support .t-declineButton",
    ".cmplz-deny",
    ".iubenda-cs-reject-btn",
)

_FIND = r"""
([known]) => {
  const vis = (el) => { const s = getComputedStyle(el); const r = el.getBoundingClientRect();
    return s.display !== 'none' && s.visibility !== 'hidden' && parseFloat(s.opacity || '1') > 0 && r.width > 0 && r.height > 0; };
  const REJECT = /^(reject|decline|deny|refuse|disagree)( all)?( cookies| optional cookies| non-essential cookies)?$|^(use |accept )?(only )?(strictly )?(necessary|essential|required)( cookies)?( only)?$|^continue without (accepting|cookies)$|^only (strictly )?(necessary|essential)( cookies)?$/i;
  const ACCEPT = /\b(accept|agree|allow|got it|i understand|ok(ay)?)\b/i;
  const BANNER = /cookie|consent|tracking|privacy/i;
  document.querySelectorAll('[data-ca-consent]').forEach(e => e.removeAttribute('data-ca-consent'));
  for (const sel of known) { const el = document.querySelector(sel); if (el && vis(el)) { el.setAttribute('data-ca-consent', 'reject'); return 'reject'; } }
  const text = (el) => (el.innerText || el.value || el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
  const inBanner = (el) => { let n = el.parentElement;
    for (let i = 0; i < 8 && n; i++, n = n.parentElement) { const t = n.innerText || ''; if (t.length < 6000 && BANNER.test(t)) return true; }
    return false; };
  const buttons = Array.from(document.querySelectorAll('button, a, [role=button], input[type=button], input[type=submit]')).filter(vis);
  const rej = buttons.find(b => REJECT.test(text(b)) && !ACCEPT.test(text(b).replace(/^accept (only )?(strictly )?(necessary|essential)/i, '')) && inBanner(b));
  if (rej) { rej.setAttribute('data-ca-consent', 'reject'); return 'reject'; }
  if (buttons.some(b => ACCEPT.test(text(b)) && text(b).length < 40 && inBanner(b) && /cookie/i.test((b.closest('div,section,aside,dialog,form') || b).innerText || ''))) return 'accept_only';
  return 'none';
}
"""

_BLOCKING = r"""
(keys) => {
  const fields = keys.map(k => document.querySelector(k)).filter(Boolean);
  const vw = innerWidth, vh = innerHeight;
  for (const el of document.querySelectorAll('body *')) {
    const s = getComputedStyle(el);
    if (s.position !== 'fixed' || s.display === 'none' || s.visibility === 'hidden' || s.pointerEvents === 'none') continue;
    if (parseFloat(s.opacity || '1') === 0 || el.id === '__career_agent_banner') continue;
    const r = el.getBoundingClientRect();
    const area = Math.max(0, Math.min(r.right, vw) - Math.max(r.left, 0)) * Math.max(0, Math.min(r.bottom, vh) - Math.max(r.top, 0));
    if (area < 0.4 * vw * vh) continue;
    if (fields.some(f => el.contains(f))) continue;  // an app shell or the dialog that holds the form itself
    return true;
  }
  return false;
}
"""


class ConsentResult(StrEnum):
    DECLINED = "DECLINED"  # clicked a reject / necessary-only button
    ACCEPT_ONLY = "ACCEPT_ONLY"  # banner offers only accept: the owner decides
    NONE = "NONE"


async def decline_cookies(page: Page) -> ConsentResult:
    """Click the privacy-preserving choice on a cookie banner, in the page or any of its frames."""
    accept_only = False
    for frame in [page.main_frame, *page.main_frame.child_frames]:
        try:
            found = await _find(frame)
            if found == "reject":
                await frame.locator("[data-ca-consent='reject']").first.click(timeout=2_000)
                return ConsentResult.DECLINED
            accept_only = accept_only or found == "accept_only"
        except PlaywrightError:
            continue  # detached frame or a button that moved: try again next cycle
    return ConsentResult.ACCEPT_ONLY if accept_only else ConsentResult.NONE


async def _find(frame: Frame) -> str:
    result: str = await frame.evaluate(_FIND, [list(KNOWN_REJECT)])
    return result


async def page_blocked(page: Page, field_keys: list[str]) -> bool:
    """A large fixed pop-up/backdrop covers the page and does not contain the form: wait for it to go."""
    blocked: bool = await page.evaluate(_BLOCKING, field_keys)
    return blocked
