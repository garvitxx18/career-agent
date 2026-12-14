"""Start the local dashboard: http://127.0.0.1:8765 (only reachable from this Mac).

  uv run python scripts/dashboard.py            # opens your browser at the dashboard
  uv run python scripts/dashboard.py --no-open

Apply opens a separate, visible browser window that fills what it knows; you finish and click Submit there.

Resume attached: config/private/resume.pdf if you put your own PDF there, otherwise your profile rendered in its
original order. Add --tailor-resume to let Gemini reorder/rephrase it per job (off by default).
Questions with no saved answer: Gemini drafts an answer from your profile facts (blue outline). --no-gemini-answers
turns that off.
"""

from __future__ import annotations

import argparse
import hashlib
import webbrowser
from datetime import date
from pathlib import Path

import uvicorn

from career_agent.adapters.discovery.ashby import AshbyAdapter
from career_agent.adapters.discovery.greenhouse import GreenhouseAdapter
from career_agent.adapters.discovery.http import SafeFetcher
from career_agent.adapters.discovery.lever import LeverAdapter
from career_agent.agents.llm import LLMGateway, VertexGeminiBackend
from career_agent.browser.assisted import AssistedSession
from career_agent.browser.llm_answer import LlmAnswerDrafter
from career_agent.browser.llm_match import LlmKeyMatcher
from career_agent.browser.navigate import GeminiNavChooser
from career_agent.config import Settings
from career_agent.dashboard.app import create_dashboard
from career_agent.dashboard.coordinator import ApplyCoordinator, job_countries
from career_agent.documents.service import ResumeService
from career_agent.domain.answers import load_answer_bank
from career_agent.domain.models import Company, Job
from career_agent.domain.profile import load_profile
from career_agent.domain.registry import load_registry
from career_agent.persistence.sqlite import SqliteStore
from career_agent.workflows.discovery import JOBS, DiscoveryService
from career_agent.workflows.service import ApplicationService, SettingsService

ROOT = Path(__file__).resolve().parents[1]
PORT = 8765


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-open", action="store_true")
    ap.add_argument("--tailor-resume", action="store_true", help="let Gemini reorder/rephrase the resume per job")
    ap.add_argument("--no-gemini-answers", action="store_true", help="never draft answers with Gemini")
    args = ap.parse_args()
    cfg = Settings()
    store = SqliteStore(cfg.state_db)
    profile = load_profile(ROOT / cfg.profile_path)
    bank_path = ROOT / "config" / "private" / "answer_bank.yaml"
    bank = load_answer_bank(bank_path) if bank_path.exists() else None
    companies = {c.company_id: c for c in load_registry(ROOT / cfg.registry_path)}
    fetcher = SafeFetcher()
    adapters = {
        "greenhouse": GreenhouseAdapter(fetcher),
        "lever": LeverAdapter(fetcher),
        "ashby": AshbyAdapter(fetcher),
    }
    discovery = DiscoveryService(store, list(companies.values()), adapters)
    settings = SettingsService(store)
    apps = ApplicationService(store)
    gateway = LLMGateway(VertexGeminiBackend(project=cfg.gcp_project), store) if cfg.gcp_project else None
    own_resume = ROOT / "config" / "private" / "resume.pdf"
    cfg.artifacts_dir.mkdir(parents=True, exist_ok=True)
    cfg.artifacts_dir.chmod(0o700)

    def job_for(job_id: str) -> Job | None:
        doc = store.get(JOBS, job_id)
        return Job.model_validate(doc) if doc else None

    def prepare_resume(job: Job, application_id: str) -> tuple[Path, str]:
        if own_resume.exists() and not args.tailor_resume:
            pdf = own_resume.read_bytes()  # the owner's own resume, unchanged
        else:
            svc = ResumeService(gateway, profile)  # type: ignore[arg-type]
            doc = svc.tailor(job) if (args.tailor_resume and gateway is not None) else svc.baseline()
            pdf = doc.rendered.pdf
        path = cfg.artifacts_dir / f"{application_id}.pdf"
        path.write_bytes(pdf)
        path.chmod(0o600)
        return path, hashlib.sha256(pdf).hexdigest()

    def session_factory(
        url: str, allowed: frozenset[str], job: Job, company: Company, pdf: Path, sha: str
    ) -> AssistedSession:
        key_matcher = drafter = nav = None
        if gateway is not None:
            nav = GeminiNavChooser(gateway, "gemini-3.5-flash-lite", job.title, company.name)
        if gateway is not None and not args.no_gemini_answers:
            key_matcher = LlmKeyMatcher(gateway, "gemini-3.5-flash-lite")
            drafter = LlmAnswerDrafter(
                gateway, "gemini-3.5-flash-lite", profile, job.title, company.name, job.description_text
            )
        return AssistedSession(
            url,
            allowed,
            profile,
            bank,
            pdf,
            sha,
            job_countries(job),
            company.name,
            cfg.browser_profiles,
            date.today(),
            headless=False,
            should_stop=lambda: settings.get().paused,
            key_matcher=key_matcher,
            drafter=drafter,
            nav_chooser=nav,
        )

    coordinator = ApplyCoordinator(store, apps, settings, job_for, companies, prepare_resume, session_factory)
    app = create_dashboard(store, settings, coordinator, discovery, {k: c.name for k, c in companies.items()}, job_for)
    print(f"Career Agent dashboard: http://127.0.0.1:{PORT}   (Ctrl+C to stop)")
    if not args.no_open:
        webbrowser.open(f"http://127.0.0.1:{PORT}")
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
    fetcher.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
