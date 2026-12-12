"""End-to-end vertical slice on the owner's Mac: live discovery -> prefilter -> Gemini match.

    CA_GCP_PROJECT=career-agent-dev-gp27 uv run python scripts/match_eval.py --max-llm 15

* Discovery: read-only public listing APIs for registry companies with DOCUMENTED_PUBLIC_API.
* Prefilter: deterministic, free. Only PASS/REVIEW jobs reach the model, capped by --max-llm.
* Uses config/private/candidate_profile.yaml (git-ignored). Results stay in memory; the printed
  table contains job titles and scores only (no personal data). Cost is printed at the end.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from datetime import date
from pathlib import Path

from career_agent.adapters.discovery.ashby import AshbyAdapter
from career_agent.adapters.discovery.greenhouse import GreenhouseAdapter
from career_agent.adapters.discovery.http import SafeFetcher
from career_agent.adapters.discovery.lever import LeverAdapter
from career_agent.agents.llm import LLMError, LLMGateway, VertexGeminiBackend
from career_agent.config import Settings
from career_agent.domain.profile import load_profile
from career_agent.domain.registry import load_registry
from career_agent.matching.match import MatchService
from career_agent.matching.prefilter import Gate, prefilter, worth_matching
from career_agent.persistence.memory import InMemoryStore
from career_agent.workflows.discovery import DiscoveryService

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-llm", type=int, default=15, help="max jobs sent to the model")
    ap.add_argument("--model", default="gemini-3.5-flash-lite")
    ap.add_argument("--companies", nargs="*", help="limit to these company ids")
    ap.add_argument("--audit", type=int, default=0, help="print N sample titles per skip/review reason")
    ap.add_argument("--no-llm", action="store_true", help="discovery + prefilter only (free)")
    args = ap.parse_args()
    project = os.environ.get("CA_GCP_PROJECT") or Settings().gcp_project  # env var, else .env
    if not project:
        print("Set CA_GCP_PROJECT in .env (e.g. CA_GCP_PROJECT=career-agent-dev-gp27)", file=sys.stderr)
        return 2

    profile = load_profile(ROOT / "config" / "private" / "candidate_profile.yaml")
    companies = load_registry(ROOT / "config" / "companies.registry.yaml")
    by_id = {c.company_id: c for c in companies}
    store = InMemoryStore()
    fetcher = SafeFetcher()
    adapters = {
        "greenhouse": GreenhouseAdapter(fetcher),
        "lever": LeverAdapter(fetcher),
        "ashby": AshbyAdapter(fetcher),
    }
    disc = DiscoveryService(store, companies, adapters)

    print("== discovery ==")
    targets = args.companies or [c.company_id for c in companies]
    for cid in targets:
        r = disc.run_company(cid)
        if r.status.value != "POLICY_BLOCKED" or args.companies:
            print(f"{cid:<14} {r.status:<15} postings={r.postings:<4} new={r.counts.get('NEW', 0):<4} {r.detail[:70]}")

    today = date.today()
    jobs = disc.jobs()
    gates = [(j, prefilter(j, by_id[j.company_id], profile, today)) for j in jobs]
    counts = Counter(g.gate for _, g in gates)
    skip_reasons = Counter(g.reasons[0].split(":")[0] for _, g in gates if g.gate is Gate.SKIP)
    review_reasons = Counter(r.split(":")[0] for _, g in gates if g.gate is Gate.REVIEW for r in g.reasons)
    print(f"\n== prefilter == {len(jobs)} open jobs -> {dict(counts)}")
    print("primary skip reasons:", skip_reasons.most_common(6))
    print("review reasons:", review_reasons.most_common(6))

    if args.audit:
        import random

        rng = random.Random(42)  # noqa: S311 - sampling for display, not security
        buckets: dict[str, list[str]] = {}
        for j, g in gates:
            if g.gate is Gate.PASS:
                key = "PASS"
            elif g.gate is Gate.SKIP:
                key = "SKIP " + g.reasons[0].split(":")[0]
            else:
                key = "REVIEW " + g.reasons[0].split(":")[0]
            line = f"{j.company_id}: {j.title} [{', '.join(j.locations)[:40]}]"
            if g.years_evidence and "years" in key:
                line += f'\n        evidence: "{g.years_evidence[:150]}"'
            buckets.setdefault(key, []).append(line)
        for key in sorted(buckets):
            items = buckets[key]
            print(f"\n-- {key} ({len(items)}) --")
            for t in rng.sample(items, min(args.audit, len(items))):
                print("   ", t[:300])

    if args.no_llm:
        fetcher.close()
        return 0

    dupes = sum(1 for j, _ in gates if j.duplicate_of)
    candidates = [j for j, g in gates if g.gate is Gate.PASS and not j.duplicate_of]
    candidates += [j for j, g in gates if g.gate is Gate.REVIEW and not j.duplicate_of and worth_matching(g, profile)]
    held = sum(1 for j, g in gates if g.gate is Gate.REVIEW and not worth_matching(g, profile))
    print(f"review held for owner (location/work authorization, no model call): {held}")
    print(f"possible duplicates not scored: {dupes}")
    candidates = candidates[: args.max_llm]
    gw = LLMGateway(VertexGeminiBackend(project=project), store)
    svc = MatchService(gw, store, profile, model=args.model)
    print(f"\n== match ({len(candidates)} jobs, model {args.model}) ==")
    rows = []
    for j in candidates:
        try:
            m = svc.evaluate(j, by_id[j.company_id])
        except LLMError as e:
            print(f"  ! {j.company_id} {j.title[:50]}: {e}")
            continue
        rows.append((m.score or 0, m, j))
    for score, m, j in sorted(rows, key=lambda x: -x[0]):
        c = m.categories
        print(
            f"{m.tier:<9} {score:5.1f}  T{c.get('technical', 0):>3} E{c.get('experience', 0):>3} "
            f"R{c.get('role_relevance', 0):>3} L{c.get('location', 0):>3} D{c.get('domain', 0):>3}  "
            f"{j.company_id:<11} {j.title[:55]:<55} {('|'.join(m.reasons + m.flags))[:70]}"
        )
    usage = gw.usage_today()
    tiers = Counter(m.tier for _, m, _ in rows)
    print(f"\ntiers: { {str(k): v for k, v in tiers.items()} }")
    print(
        f"LLM calls: {usage.get('calls', 0)}  tokens: {usage.get('total_tokens', 0)}  "
        f"est cost: ${usage.get('est_cost_usd', 0):.4f}"
    )
    print("Note: scores are uncalibrated heuristics, not interview probability.")
    fetcher.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
