"""Refresh the jobs inbox: discover jobs, prefilter for free, match the best candidates with Gemini.

  uv run python scripts/refresh.py               # all registry companies, up to 15 new model calls
  uv run python scripts/refresh.py --max-llm 30
  uv run python scripts/refresh.py --no-llm      # free: discovery + prefilter only

Saves to the local database (~/.career-agent/state.db). Matches are cached: unchanged jobs cost nothing.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

from career_agent.adapters.discovery.ashby import AshbyAdapter
from career_agent.adapters.discovery.greenhouse import GreenhouseAdapter
from career_agent.adapters.discovery.http import SafeFetcher
from career_agent.adapters.discovery.lever import LeverAdapter
from career_agent.agents.llm import LLMGateway, VertexGeminiBackend
from career_agent.config import Settings
from career_agent.domain.profile import load_profile
from career_agent.domain.registry import load_registry
from career_agent.matching.match import MatchService
from career_agent.persistence.sqlite import SqliteStore
from career_agent.pipeline import refresh
from career_agent.workflows.discovery import DiscoveryService

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-llm", type=int, default=15, help="max NEW model calls this run (cached ones are free)")
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--companies", nargs="*")
    ap.add_argument("--model", default="gemini-3.5-flash-lite")
    args = ap.parse_args()
    settings = Settings()
    store = SqliteStore(settings.state_db)
    profile = load_profile(ROOT / settings.profile_path)
    companies = load_registry(ROOT / settings.registry_path)
    by_id = {c.company_id: c for c in companies}
    fetcher = SafeFetcher()
    adapters = {
        "greenhouse": GreenhouseAdapter(fetcher),
        "lever": LeverAdapter(fetcher),
        "ashby": AshbyAdapter(fetcher),
    }
    disc = DiscoveryService(store, companies, adapters)
    matcher = None
    gw = None
    if not args.no_llm:
        if not settings.gcp_project:
            print("Set CA_GCP_PROJECT in .env, or use --no-llm", file=sys.stderr)
            return 2
        gw = LLMGateway(VertexGeminiBackend(project=settings.gcp_project), store)
        matcher = MatchService(gw, store, profile, model=args.model)
    try:
        print("Refreshing (first run takes a few minutes; later runs are quicker) ...", flush=True)
        r = refresh(
            store,
            disc,
            by_id,
            profile,
            matcher,
            args.max_llm,
            date.today(),
            args.companies,
            progress=lambda m: print("  " + m, flush=True),
        )
    finally:
        fetcher.close()
    ok = sum(1 for s in r.companies.values() if s in ("OK", "SUSPICIOUS"))
    print(f"companies fetched: {ok}/{len(r.companies)}   open jobs: {r.open_jobs}   prefilter: {dict(r.gates)}")
    print(
        f"matched this run: {r.matched} (errors {r.match_errors})   tiers: {dict(r.tiers)}   "
        f"held for you (location/visa): {r.held_for_owner}"
    )
    if gw is not None:
        u = gw.usage_today()
        print(f"Gemini today: {u.get('calls', 0)} calls, est ${u.get('est_cost_usd', 0):.4f}")
    print("Open the dashboard: uv run python scripts/dashboard.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
