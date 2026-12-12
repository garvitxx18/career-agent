# Implementation Plan

**Basis:** CLAUDE.md §13, plus the M00 findings. Each milestone ends at a gate you review.

## Minimal end-to-end vertical slice (target: end of M03)

> **Greenhouse/Lever feed → normalized job → deterministic pre-filter → Gemini match with evidence → tailored ATS-friendly PDF → "prepared manual apply" packet in the dashboard → you apply yourself → status tracked.**

The slice needs no portal accounts, no Gmail and no browser automation, and it delivers value immediately. The browser, auth and email layers (M04–M05) are added behind it.

## Milestones

### M01 — Foundation (local only)
**Tasks:**
- `pyproject.toml` with pinned deps: google-adk 2.16.1, fastapi, pydantic 2, google-cloud-firestore, playwright 1.66.0, pytest. Use `uv` or pip-tools with a lockfile.
- Config loading via pydantic-settings and `.env`.
- Domain models: Job, JobSource, Company, PortalPolicy, CandidateFact, Application, Approval, AuditEvent.
- Repository interfaces with in-memory and Firestore-emulator implementations.
- State-machine skeleton with transition tests.
- Redaction utility.
- CI: GitHub Actions running lint, type-check, unit tests and secret scanning.

**Acceptance:**
- `make test` is green.
- Transition table tests cover all charter states.
- The duplicate-application `create()` test fails a second insert.
- gitleaks passes.

**Depends on:** ADR-0002 approval.

### M02 — Discovery and canonicalization
**Tasks:**
- Greenhouse and Lever adapters over the public listing APIs.
- An Ashby adapter, once a working token is found.
- Normalization; canonical key `(company_id, requisition_id)` with a fingerprint fallback.
- First-seen and last-seen tracking; closed-job detection that requires 2 consecutive misses and tolerates transient errors.
- URL allowlist and SSRF guard.
- Manual URL import.
- Recorded fixtures from 6 confirmed boards (Stripe, Coinbase, Databricks, GitLab, CRED, plus one of Razorpay/PhonePe/Postman once its token is verified). Record them from your Mac, because the cloud workspace can't reach the APIs.

**Acceptance:**
- 3+ adapter fixture suites.
- Dedup, repost, changed-description and closed tests.
- Provenance stored per source.

### M03 — Profile, matching, resume
**Tasks:**
- Versioned candidate profile built from your resume. It lives in git-ignored `config/private/`; facts have IDs.
- Pre-filter rules: role families, 2–4 yrs band, Pune/Bengaluru/remote (India or global), ≥ ₹20 LPA where stated.
- ADK match agent with a structured score, explanation and fact IDs.
- Resume agent that selects and rephrases facts.
- Deterministic single-column PDF template.
- Claim validator.
- Text-extraction check.
- Dashboard v0: jobs inbox, plus prepared-apply packets.

**Acceptance:**
- Golden set of about 30 jobs, including negatives, with expected gates.
- 0 unsupported claims across the golden set.
- PDF text extraction matches the content model.

### M04 — Authentication feasibility
**Tasks:**
- Mock auth matrix (charter §7).
- Gmail OAuth with a dedicated account, read-only, label-scoped polling, and a 7-day reauthorization alert.
- Recruitment email classifier on fixtures.
- A written plan for 1–2 real portal accounts, each **individually approved by you**.

**Acceptance:**
- Secret-isolation tests.
- Stale, duplicate and expired OTP fixtures.
- Gmail reauthorization runbook.

### M05 — Browser executor (synthetic portals only)
**Tasks:**
- Local synthetic Greenhouse-like, Workday-like and ORC-like forms covering multi-page flows, conditional fields, uploads, redirects, CAPTCHA markers and self-ID fields.
- Playwright executor with typed results.

**Acceptance:** all synthetic scenarios pass with 0 live submissions.

### M06 — Durable workflow, policy, dashboard
**Tasks:** approval binding, outbox, task replay, kill switch, human queue, `SUBMISSION_UNKNOWN` reconciliation.

**Acceptance:**
- Concurrency and replay tests.
- 100% unauthorized-submission prevention in the suite.

### M07 — GCP dev deployment (your approval)
**Tasks:** Terraform plan, IAM matrix, budget alerts, private access (IAP or IAM), cost check against the model.

**Acceptance:**
- Approved plan applied.
- Rollback and destroy documented.
- 1-week cost observation.

### M08 — Assisted pilot (separate approval)
3–5 real, relevant applications if a portal permits it. Otherwise prepared manual apply with tracked outcomes.

### M09 — Controlled expansion
Grow the registry toward 100–200 monitored companies.

## Immediate next task (after you review M00)
**M01-T1:** scaffold `pyproject.toml`, domain models and the state machine with tests on branch `feature/m01-foundation`.
