"""Reproducible monthly cost model for Career Agent (M00).

All unit prices are copied from the official pricing pages listed in
docs/research/M00_GCP_COST_AND_INFRA.md (retrieved Oct-Dec 2026). They are
list prices in USD; asia-south1 is Tier 1 for Cloud Run. Re-verify before
provisioning. INR conversion uses an ASSUMED rate; it is not a quote.

Run:  python3 scripts/cost_model.py
"""

from dataclasses import dataclass

USD_INR = 88.0  # assumption, verify at provisioning time
DAYS = 30

# --- Unit prices (USD) ---
RUN_JOB_VCPU_S = 0.000018  # Cloud Run jobs / instance-based, per vCPU-second
RUN_JOB_GIB_S = 0.000002  # per GiB-second
RUN_FREE_VCPU_S = 240_000  # jobs free tier per billing account per month
RUN_FREE_GIB_S = 450_000
RUN_REQ_VCPU_S = 0.000024  # request-based services, active CPU
RUN_REQ_GIB_S = 0.0000025
RUN_REQ_FREE_VCPU_S = 180_000
RUN_REQ_FREE_GIB_S = 360_000

FIRESTORE_FREE_READS_DAY = 50_000
FIRESTORE_FREE_WRITES_DAY = 20_000
FIRESTORE_READ_PER_100K = 0.03
FIRESTORE_WRITE_PER_100K = 0.09

CLOUDSQL_F1_MICRO_MONTH = 0.0105 * 730  # shared core, no SLA
CLOUDSQL_SSD_GIB_MONTH = 0.17

SCHEDULER_FREE_JOBS = 3
SCHEDULER_PER_JOB = 0.10
SECRETS_FREE_VERSIONS = 6
SECRET_VERSION_MONTH = 0.000082192 * 730  # ~0.06 per version-month

# Gemini on Vertex AI, global endpoint, <=200K context, per 1M tokens
MODELS = {
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.8-flash (intro, to 2026-12-31)": (0.75, 3.75),
    "gemini-3.8-flash (from 2027-01-01)": (1.50, 7.50),
}


@dataclass
class Scenario:
    name: str
    jobs_screened_by_llm_per_day: int  # after deterministic pre-filter
    match_in_tokens: int
    match_out_tokens: int
    resumes_per_day: int  # tailored resume + form mapping
    resume_in_tokens: int
    resume_out_tokens: int
    discovery_runs_per_day: int
    discovery_run_seconds: int
    discovery_vcpu: float
    discovery_gib: float
    browser_sessions_per_day: int
    browser_session_seconds: int
    browser_vcpu: float
    browser_gib: float
    firestore_reads_day: int
    firestore_writes_day: int
    scheduler_jobs: int
    secret_versions: int


SCENARIOS = [
    Scenario(
        "LOW  (discovery + matching, ~1 app/day)",
        20,
        5000,
        800,
        1,
        12000,
        3000,
        4,
        120,
        1,
        1,
        1,
        300,
        2,
        4,
        5000,
        1500,
        3,
        6,
    ),
    Scenario(
        "MED  (3 apps/day, wider screening)",
        60,
        5000,
        800,
        3,
        12000,
        3000,
        6,
        180,
        1,
        1,
        3,
        420,
        2,
        4,
        15000,
        4000,
        4,
        8,
    ),
    Scenario(
        "HIGH (10 apps/day, 150 screened)",
        150,
        5000,
        800,
        10,
        12000,
        3000,
        8,
        240,
        1,
        1,
        10,
        480,
        2,
        4,
        40000,
        12000,
        5,
        10,
    ),
]


def run_cost(s: Scenario) -> float:
    vcpu = (
        s.discovery_runs_per_day * s.discovery_run_seconds * s.discovery_vcpu
        + s.browser_sessions_per_day * s.browser_session_seconds * s.browser_vcpu
    ) * DAYS
    gib = (
        s.discovery_runs_per_day * s.discovery_run_seconds * s.discovery_gib
        + s.browser_sessions_per_day * s.browser_session_seconds * s.browser_gib
    ) * DAYS
    jobs = max(0, vcpu - RUN_FREE_VCPU_S) * RUN_JOB_VCPU_S + max(0, gib - RUN_FREE_GIB_S) * RUN_JOB_GIB_S
    # API service: assume 2,000 requests/day x 0.3 s at 1 vCPU / 0.5 GiB -> inside free tier
    api_vcpu = 2000 * 0.3 * DAYS
    api_gib = api_vcpu * 0.5
    api = max(0, api_vcpu - RUN_REQ_FREE_VCPU_S) * RUN_REQ_VCPU_S + max(0, api_gib - RUN_REQ_FREE_GIB_S) * RUN_REQ_GIB_S
    return jobs + api


def firestore_cost(s: Scenario) -> float:
    r = max(0, s.firestore_reads_day - FIRESTORE_FREE_READS_DAY) * DAYS / 100_000 * FIRESTORE_READ_PER_100K
    w = max(0, s.firestore_writes_day - FIRESTORE_FREE_WRITES_DAY) * DAYS / 100_000 * FIRESTORE_WRITE_PER_100K
    return r + w


def llm_cost(s: Scenario, price: tuple[float, float]) -> float:
    pin, pout = price
    daily = (
        s.jobs_screened_by_llm_per_day * (s.match_in_tokens * pin + s.match_out_tokens * pout)
        + s.resumes_per_day * (s.resume_in_tokens * pin + s.resume_out_tokens * pout)
    ) / 1e6
    return daily * DAYS


def fixed_misc(s: Scenario) -> float:
    sched = max(0, s.scheduler_jobs - SCHEDULER_FREE_JOBS) * SCHEDULER_PER_JOB
    secrets = max(0, s.secret_versions - SECRETS_FREE_VERSIONS) * SECRET_VERSION_MONTH
    gcs_and_logs = 0.50  # allowance: <5 GB GCS + logs under free ingestion; verify
    registry = 0.30  # Artifact Registry allowance (~3 GB images); verify
    return sched + secrets + gcs_and_logs + registry


def main() -> None:
    print(f"Assumed USD->INR: {USD_INR}\n")
    for s in SCENARIOS:
        base = run_cost(s) + firestore_cost(s) + fixed_misc(s)
        print(s.name)
        print(f"  Cloud Run (after free tier): ${run_cost(s):.2f}")
        print(f"  Firestore (after free quota): ${firestore_cost(s):.2f}")
        print(f"  Scheduler/Secrets/GCS/Logs/Registry allowance: ${fixed_misc(s):.2f}")
        for m, p in MODELS.items():
            total = base + llm_cost(s, p)
            print(f"  LLM {m:<42} ${llm_cost(s, p):6.2f} -> total ${total:6.2f}  (~Rs {total * USD_INR:,.0f}/month)")
        print()
    sql = CLOUDSQL_F1_MICRO_MONTH + 10 * CLOUDSQL_SSD_GIB_MONTH
    print(
        f"Cloud SQL alternative (db-f1-micro + 10 GiB SSD, always on, no SLA): "
        f"${sql:.2f}/month (~Rs {sql * USD_INR:,.0f}) added on top of every scenario."
    )


if __name__ == "__main__":
    main()
