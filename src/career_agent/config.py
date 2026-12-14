"""Runtime settings from environment / .env (prefix CA_). No secret values live here."""

from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

from career_agent.domain.enums import Mode


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CA_", env_file=".env", extra="ignore")

    env: str = "local"
    mode: Mode = Mode.DISCOVERY_ONLY
    gcp_project: str | None = None
    gcp_region: str = "asia-south1"
    vertex_location: str = "global"
    model_screen: str | None = None
    model_tailor: str | None = None
    daily_token_budget: int = 400_000
    max_applications_per_day: int = 0
    store: str = "memory"  # memory | firestore | sqlite
    state_db: Path = Path.home() / ".career-agent" / "state.db"  # local durable store (outside the repo)
    browser_profiles: Path = Path.home() / ".career-agent" / "browser-profiles"  # saved sign-ins per site
    artifacts_dir: Path = Path.home() / ".career-agent" / "artifacts"  # tailored resume PDFs
    registry_path: Path = Path("config/companies.registry.yaml")
    profile_path: Path = Path("config/private/candidate_profile.yaml")
    display_tz: str = "Asia/Kolkata"
