"""READ-ONLY inspection of real public application forms (owner-approved 2026-12-14).

  uv run python scripts/inspect_form.py URL [URL ...] [--headed] [--country IN]

--headed opens a visible window, slowed down, and outlines every detected question on the page:
green = answered from your profile, orange = needs you, red = sensitive or consent (always you).
The outline is drawn only in your browser window; nothing is sent. Press Enter to move on.

What it does: opens each page in a fresh isolated browser, reads the form's labels, field types,
required flags and options, and shows how each field would be answered (profile / owner / sensitive...).
What it never does: type, select, tick, upload, click, sign in, or send anything. Every write request
(POST/PUT/...) from the page is aborted by the network guard; leaving the posting host is aborted too.

Allowed hosts: Greenhouse hosted boards and Lever. Ashby is excluded: its form loads through /api/,
which jobs.ashbyhq.com/robots.txt disallows. Max 5 URLs per run, one at a time, 3 s apart.
Output: a table here and JSON (structure only, no values) under out/forms/.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from career_agent.adapters.discovery.greenhouse import GreenhouseAdapter
from career_agent.adapters.discovery.http import FetchError, SafeFetcher
from career_agent.adapters.discovery.lever import LeverAdapter
from career_agent.agents.llm import LLMGateway, VertexGeminiBackend
from career_agent.browser.executor import FormExecutor
from career_agent.browser.guard import GuardMode, NetworkGuard
from career_agent.browser.launch import browser_session, guarded_context
from career_agent.browser.llm_match import LlmKeyMatcher
from career_agent.browser.mapping import AUTO_SOURCES, AnswerSource, FillPlan
from career_agent.config import Settings
from career_agent.domain.answers import AnswerBank, load_answer_bank
from career_agent.domain.geo import countries_from_locations
from career_agent.domain.profile import load_profile
from career_agent.domain.registry import load_registry
from career_agent.persistence.memory import InMemoryStore

ROOT = Path(__file__).resolve().parents[1]
ALLOWED = {"job-boards.greenhouse.io", "job-boards.eu.greenhouse.io", "boards.greenhouse.io", "jobs.lever.co"}
MAX_URLS = 5


def normalize(url: str) -> str:
    parts = urlsplit(url.strip())
    if parts.scheme != "https" or parts.netloc.lower() not in ALLOWED or parts.username or parts.password:
        raise ValueError(f"not an allowed https posting URL: {parts.netloc or url}")
    path = parts.path.rstrip("/")
    if parts.netloc == "jobs.lever.co" and not path.endswith("/apply"):
        path += "/apply"
    query = f"?gh_jid={m.group(1)}" if (m := re.search(r"gh_jid=(\d+)", parts.query)) else ""
    return f"https://{parts.netloc.lower()}{path}{query}"


_HIGHLIGHT = """
(items) => { for (const [key, color, tag] of items) {
  const els = document.querySelectorAll(key); if (!els.length) continue;
  const box = els.length > 1 ? (els[0].closest('fieldset,[role=radiogroup],[role=group]') || els[0]) : els[0];
  const target = (box.type === 'file' && box.closest('label,div')) || box;
  target.style.outline = '3px solid ' + color; target.style.outlineOffset = '2px';
  target.setAttribute('title', 'career-agent: ' + tag);
} }
"""
_COLORS = {
    AnswerSource.MANUAL_SENSITIVE: "#d32f2f",
    AnswerSource.MANUAL_DECLARATION: "#d32f2f",
    AnswerSource.MISSING: "#f57c00",
    AnswerSource.SKIP_OPTIONAL: "#9e9e9e",
}


def highlight_items(plan: FillPlan) -> list[list[str]]:
    return [
        [p.key, "#2e7d32" if p.source in AUTO_SOURCES else _COLORS.get(p.source, "#9e9e9e"), p.source.value]
        for p in plan.fields
    ]


def company_for(url: str) -> str | None:
    """Company name from the registry by ATS tenant (first path segment), for 'worked at X before?' questions."""
    tenant = urlsplit(url).path.strip("/").split("/")[0].lower()
    for c in load_registry(ROOT / Settings().registry_path):
        if (c.ats_tenant or "").lower() == tenant:
            return c.name
    return None


def job_countries(url: str) -> tuple[str | None, list[str]]:
    """Countries from the posting's location in the public listing API (same API discovery uses)."""
    parts = urlsplit(url)
    segs = parts.path.strip("/").split("/")
    company = next(
        (c for c in load_registry(ROOT / Settings().registry_path) if (c.ats_tenant or "").lower() == segs[0].lower()),
        None,
    )
    if company is None:
        return None, []
    fetcher = SafeFetcher()
    try:
        if parts.netloc == "jobs.lever.co" and len(segs) >= 2:
            posting = LeverAdapter(fetcher).get_posting(company, segs[1])
        elif "greenhouse" in parts.netloc and "jobs" in segs:
            posting = GreenhouseAdapter(fetcher).get_posting(company, segs[segs.index("jobs") + 1])
        else:
            return None, []
    except FetchError:
        return None, []
    finally:
        fetcher.close()
    found = countries_from_locations(posting.locations)
    return (",".join(sorted(found)) or None), posting.locations


def load_bank() -> AnswerBank | None:
    path = ROOT / "config" / "private" / "answer_bank.yaml"
    return load_answer_bank(path) if path.exists() else None


async def inspect_one(
    url: str, headed: bool, country: str | None, matcher: LlmKeyMatcher | None = None
) -> dict[str, object]:
    profile_path = ROOT / "config" / "private" / "candidate_profile.yaml"
    if not profile_path.exists():
        profile_path = ROOT / "config" / "candidate_profile.example.yaml"
    profile = load_profile(profile_path)
    host = urlsplit(url).netloc
    guard = NetworkGuard(frozenset({host}), GuardMode.READ_ONLY)
    async with (
        browser_session(headless=not headed, slow_mo=300 if headed else 0) as browser,
        guarded_context(browser, guard) as ctx,
    ):
        page = await ctx.new_page()
        ex = FormExecutor(
            page,
            guard,
            profile,
            None,
            None,
            country,
            date.today(),
            bank=load_bank(),
            company_name=company_for(url),
            matcher=matcher,
        )
        r = await ex.draft(url, fill=False)
        if headed and r.steps:
            await page.evaluate(_HIGHLIGHT, highlight_items(r.plan))
            await asyncio.to_thread(
                input,
                "\n  Browser open: green=profile, orange=you, red=sensitive/consent, "
                "grey=optional. Press Enter to continue... ",
            )
    by_key = {p.key: p for p in r.plan.fields}
    fields = [
        {
            "label": f.label,
            "kind": f.kind.value,
            "required": f.required,
            "options": f.options[:12],
            "answer": by_key[f.key].source.value,
            "rule": by_key[f.key].rule,
        }
        for step in r.steps
        for f in step.fields
    ]
    return {
        "url": url,
        "status": r.status.value,
        "reason": r.reason,
        "steps": len(r.steps),
        "blockers": sorted({b.value for s in r.steps for b in s.blockers}),
        "submit_label": r.steps[-1].submit_label if r.steps else None,
        "fields": fields,
        "writes_blocked": len(guard.blocked("blocked_write")),
        "navigations_blocked": sorted({e.host for e in guard.blocked("blocked_navigation")}),
    }


def show(res: dict[str, object]) -> None:
    fields = res["fields"]
    assert isinstance(fields, list)
    print(
        f"\n=== {res['url']}\nstatus={res['status']} ({res['reason']}) steps={res['steps']} "
        f"blockers={res['blockers'] or '-'} submit={res['submit_label']!r} writes_blocked={res['writes_blocked']}"
    )
    for f in fields:
        print(f"  {'*' if f['required'] else ' '} {f['kind']:<9} {f['answer']:<19} {f['label'][:80]}")
    auto = {s.value for s in AUTO_SOURCES}
    req = [f for f in fields if f["required"]]
    c = Counter("auto" if f["answer"] in auto else f["answer"] for f in req)
    print(
        f"  required: {len(req)} | auto {c.get('auto', 0)} | owner/missing {c.get('MISSING', 0)} | "
        f"sensitive {c.get('MANUAL_SENSITIVE', 0)} | declarations {c.get('MANUAL_DECLARATION', 0)}"
    )


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("urls", nargs="+")
    ap.add_argument("--headed", action="store_true", help="show the browser window")
    ap.add_argument(
        "--country",
        default=None,
        help="override the job's countries, e.g. IN or CA,GB,PL (default: read from the job listing)",
    )
    ap.add_argument(
        "--llm",
        action="store_true",
        help="ask Gemini which saved answer an unmatched required question means (key only, ~₹0.02)",
    )
    args = ap.parse_args()
    if len(args.urls) > MAX_URLS:
        print(f"at most {MAX_URLS} URLs per run", file=sys.stderr)
        return 2
    try:
        urls = [normalize(u) for u in args.urls]
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    out = ROOT / "out" / "forms"
    out.mkdir(parents=True, exist_ok=True)
    matcher = None
    if args.llm:
        project = Settings().gcp_project
        if not project:
            print("--llm needs CA_GCP_PROJECT in .env", file=sys.stderr)
            return 2
        matcher = LlmKeyMatcher(
            LLMGateway(VertexGeminiBackend(project=project), InMemoryStore()), "gemini-3.5-flash-lite"
        )
    print("answer bank:", "loaded" if load_bank() else "not found (run scripts/answer_bank.py init)")
    for i, url in enumerate(urls):
        if i:
            await asyncio.sleep(3)
        country = args.country
        if country is None:
            country, locations = job_countries(url)
            print(
                f"\njob location: {'; '.join(locations) or 'unknown'} -> countries: {country or 'unknown (you answer)'}"
            )
        res = await inspect_one(url, args.headed, country, matcher)
        show(res)
        slug = re.sub(r"[^a-z0-9]+", "-", urlsplit(url).path.lower()).strip("-")[:80]
        (out / f"{urlsplit(url).netloc}_{slug}.json").write_text(json.dumps(res, indent=2))
    print(f"\nJSON written to {out.relative_to(ROOT)}/ (structure only; no values were typed or sent)")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
