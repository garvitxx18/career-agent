"""Generate a tailored resume for one live job (owner runs on the Mac).

    uv run python scripts/resume_eval.py --company gitlab --title "Enterprise Applications Developer"
    uv run python scripts/resume_eval.py --baseline

Writes out/<name>.pdf (git-ignored: contains your contact details) and prints a truth report:
every line's source fact id and any line that was replaced by the verbatim fact.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from career_agent.adapters.discovery.ashby import AshbyAdapter
from career_agent.adapters.discovery.greenhouse import GreenhouseAdapter
from career_agent.adapters.discovery.http import SafeFetcher
from career_agent.adapters.discovery.lever import LeverAdapter
from career_agent.agents.llm import LLMGateway, VertexGeminiBackend
from career_agent.config import Settings
from career_agent.documents.service import ResumeService, TailoredResume
from career_agent.domain.profile import load_profile
from career_agent.domain.registry import load_registry
from career_agent.persistence.memory import InMemoryStore
from career_agent.workflows.discovery import DiscoveryService

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "out"


def report(t: TailoredResume, path: Path) -> None:
    d = t.document
    print(f"\nPDF: {path}  pages={t.rendered.pages}  sha256={t.rendered.sha256[:16]}…")
    for fid, text in d.summary:
        print(f"  [summary {fid}] {text}")
    for rb in d.roles:
        print(f"  {rb.role.title} @ {rb.role.employer}")
        for fid, text in rb.bullets:
            print(f"    [{fid}] {text}")
    for fid, text in d.projects:
        print(f"  [project {fid}] {text[:120]}")
    print("  skills:", "; ".join(f"{label}: {', '.join(items)}" for label, items in d.skills))
    print(f"\nviolations ({len(t.violations)}): lines replaced by verbatim facts or dropped")
    for v in t.violations:
        print("   -", v)
    if t.usage:
        print(f"\nmodel={t.usage.model} tokens={t.usage.total} est cost=${t.usage.cost_usd() or 0:.4f}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--company")
    ap.add_argument("--title", help="substring of the job title")
    ap.add_argument("--baseline", action="store_true", help="all facts, no model call")
    ap.add_argument("--model", default="gemini-3.8-flash")
    args = ap.parse_args()

    profile = load_profile(ROOT / "config" / "private" / "candidate_profile.yaml")
    OUT.mkdir(exist_ok=True)
    project = os.environ.get("CA_GCP_PROJECT") or Settings().gcp_project
    store = InMemoryStore()

    if args.baseline:
        from career_agent.agents.llm import FakeBackend  # baseline never calls a model

        svc = ResumeService(LLMGateway(FakeBackend(), store), profile)
        t = svc.baseline()
        path = OUT / "resume_baseline.pdf"
        path.write_bytes(t.rendered.pdf)
        report(t, path)
        return 0

    if not (args.company and args.title and project):
        print("Need --company, --title and CA_GCP_PROJECT (in .env)", file=sys.stderr)
        return 2
    fetcher = SafeFetcher()
    adapters = {
        "greenhouse": GreenhouseAdapter(fetcher),
        "lever": LeverAdapter(fetcher),
        "ashby": AshbyAdapter(fetcher),
    }
    disc = DiscoveryService(store, load_registry(ROOT / "config" / "companies.registry.yaml"), adapters)
    run = disc.run_company(args.company)
    matches = [j for j in disc.jobs(args.company) if args.title.lower() in j.title.lower()]
    if not matches:
        print(f"No open {args.company} job title contains '{args.title}' (run status {run.status})", file=sys.stderr)
        return 1
    job = matches[0]
    print(f"Job: {job.title} [{', '.join(job.locations)}] {job.official_url}")
    svc = ResumeService(LLMGateway(VertexGeminiBackend(project), store), profile, model=args.model)
    try:
        t = svc.tailor(job)
    except Exception as exc:  # report and exit cleanly; nothing is written
        print(f"Resume not generated: {exc}", file=sys.stderr)
        return 1
    safe = "".join(c if c.isalnum() else "_" for c in f"{args.company}_{job.title}")[:80]
    path = OUT / f"resume_{safe}.pdf"
    path.write_bytes(t.rendered.pdf)
    report(t, path)
    fetcher.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
