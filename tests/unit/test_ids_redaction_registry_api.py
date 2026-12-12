import logging
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from career_agent.api.app import create_app
from career_agent.config import Settings
from career_agent.domain.enums import AutomationPermission, DiscoveryPermission
from career_agent.domain.ids import application_id, canonical_job_id, provisional_job_fingerprint
from career_agent.domain.registry import load_registry
from career_agent.observability.redaction import REDACTED, RedactingFilter, redact

ROOT = Path(__file__).resolve().parents[2]

# ---------------- ids ----------------


def test_application_id_is_deterministic_and_normalized():
    assert application_id("me", "gs", "REQ 1") == application_id("me", "gs", "  req   1 ")
    assert application_id("me", "gs", "1") != application_id("me", "ms", "1")
    assert application_id("me", "gs", "1") != application_id("you", "gs", "1")


@pytest.mark.parametrize("bad", ["", "   ", "a\x1fb"])
def test_application_id_rejects_bad_parts(bad):
    with pytest.raises(ValueError):
        application_id("me", "gs", bad)


def test_job_keys():
    assert canonical_job_id("stripe", "123") != canonical_job_id("coinbase", "123")
    assert provisional_job_fingerprint("s", "Backend Engineer", "Bengaluru", "x") == provisional_job_fingerprint(
        "s", "backend  engineer", "BENGALURU", "x"
    )


# ---------------- redaction ----------------


@pytest.mark.parametrize(
    "secret",
    [
        # Synthetic token *shapes* built at runtime so secret scanners don't flag the source.
        "ya29" + "." + "x" * 30,
        "1/" + "/" + "y" * 30,
        "eyJ" + "a" * 12 + "." + "b" * 12 + "." + "c" * 12,
        "Bear" + "er " + "z" * 30,
        "someone@example.com",
        "+91 98765 43210",
        "9876543210",
    ],
)
def test_redacts_secrets_and_contact_details(secret):
    out = redact(f"value: {secret} end")
    assert secret not in out and REDACTED in out


@pytest.mark.parametrize(
    "text,leak",
    [
        ("pass" + "word=" + "fake-value-1", "fake-value-1"),
        ("Your verification code is 482913", "482913"),
        ("OTP: 1234", "1234"),
        ("https://x.example/verify?token=abc123&u=1", "abc123"),
        ('cookie: "sid=deadbeef"', "deadbeef"),
    ],
)
def test_redacts_credentials_in_context(text, leak):
    assert leak not in redact(text)


def test_logging_filter_redacts_args(caplog):
    logger = logging.getLogger("ca.test")
    logger.addFilter(RedactingFilter())
    with caplog.at_level(logging.INFO, logger="ca.test"):
        logger.info("login for %s with pass" + "word=%s", "someone@example.com", "fake-value-2")
    assert "someone@example.com" not in caplog.text and "fake-value-2" not in caplog.text


def test_keeps_ordinary_text():
    assert redact("Backend Engineer, Bengaluru, 3-5 years Java") == "Backend Engineer, Bengaluru, 3-5 years Java"


# ---------------- registry ----------------


def test_registry_loads_and_is_conservative():
    companies = load_registry(ROOT / "config" / "companies.registry.yaml")
    ids = {c.company_id for c in companies}
    assert len(companies) == 18
    assert "goldman-sachs" in ids
    assert not ids & {"deutsche-bank", "dws"}, "current employer must stay excluded"
    assert all(c.application_automation_permission is not AutomationPermission.VERIFIED_ALLOWED for c in companies)
    gs = next(c for c in companies if c.company_id == "goldman-sachs")
    assert gs.discovery_permission is DiscoveryPermission.ROBOTS_DISALLOWED


# ---------------- API ----------------


@pytest.fixture
def client():
    return TestClient(create_app(Settings(registry_path=ROOT / "config" / "companies.registry.yaml")))


def test_health_defaults(client):
    assert client.get("/health").json() == {"status": "ok", "mode": "DISCOVERY_ONLY", "paused": "false"}


def test_kill_switch_endpoint(client):
    assert client.post("/settings/pause", json={"paused": True}).json()["paused"] is True
    assert client.get("/health").json()["paused"] == "true"
    assert client.post("/settings/pause", json={"paused": False}).json()["paused"] is False


def test_companies_endpoint(client):
    assert len(client.get("/companies").json()) == 18


def test_non_local_requires_auth():
    with pytest.raises(RuntimeError, match="authentication"):
        create_app(Settings(env="dev"))


# ---------------- repo hygiene ----------------


def _tracked() -> list[str]:
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True)  # noqa: S607
    return out.stdout.split()


def test_no_private_files_tracked():
    tracked = _tracked()
    assert not [p for p in tracked if p.startswith("config/private/")]
    assert not [p for p in tracked if p.endswith((".pdf", ".docx")) and not p.startswith("tests/fixtures/")]
    assert ".env" not in tracked


def test_gitignore_covers_secrets():
    gi = (ROOT / ".gitignore").read_text()
    for pattern in ["config/private/", ".env", "*.pdf", "storage_state*.json", "client_secret*.json"]:
        assert pattern in gi
