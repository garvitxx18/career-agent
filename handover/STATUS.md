# STATUS: Career Agent

**Updated:** 2026-12-13 (Asia/Kolkata) · **Milestone:** M01 complete, awaiting your review · **Branches:** `feature/m00-feasibility` (M00), `feature/m01-foundation` (M01, based on M00) · **Remote:** `garvitxx18/career-agent` (private)

## Owner decisions (2026-12-13)
- M00 approved: company list accepted as proposed; ADRs 0001–0006 approved, including **Firestore** as the canonical DB.
- **Deutsche Bank / DWS excluded** permanently (registry `excluded:`; a test enforces it).
- Juspay (former employer) stays in the proposed list as `UNVERIFIED`; it is not excluded.

## M01: foundation (done)

| Area | Delivered |
|---|---|
| Project | `pyproject.toml` (Python ≥3.12) and `uv.lock` (exact pins: pydantic 2.14.4, fastapi 0.168.0, google-cloud-firestore 2.34.3, …). Extras `agents` (google-adk 2.16.1) and `browser` (playwright 1.66.0) are pinned but not yet installed. |
| Domain | `domain/enums.py`, `models.py` (UTC-only timestamps, frozen models), `ids.py` (deterministic application id = hash of candidate/company/requisition), `registry.py` |
| Workflow | `workflows/state_machine.py`: the charter §9 table plus guards. MODEL can never transition. Approve and withdraw are owner-only. SUBMITTING is reachable only from APPROVED and ends only in CONFIRMED/UNKNOWN. UNKNOWN is never retried. No re-entry into the pre-submit path after an attempt. Confirmation needs evidence. |
| Service | `workflows/service.py`: idempotent create; transactional transition writing state, audit event, idempotency record and outbox atomically; lease locks; settings and kill switch (owner-only) |
| Policy | `policy/engine.py`: deterministic. Kill switch, mode, discovery permission, automation permission (only `VERIFIED_ALLOWED`), destination allowlist, approval binding (digest, expiry, one-time, owner, operation), open-job check, daily limit (default **0**), token budget |
| Persistence | `persistence/base.py` contract; `memory.py` (optimistic transactions, read-before-write enforced); `firestore.py` (ADR-0002) |
| Security | `observability/redaction.py` + logging filter (tokens, JWTs, OTPs, passwords, cookies, emails, phones, URL secrets) |
| API | `api/app.py`: `/health`, `/settings`, `POST /settings/pause`, `/companies`. Refuses non-local start without owner auth. |
| CI | `.github/workflows/ci.yml`: ruff, mypy (strict), pytest; Firestore-emulator job; gitleaks |
| Dev | `Makefile`, `docs/runbooks/LOCAL_DEV.md` |

## Test results (executed 2026-12-13 in the cloud workspace)
- `uv run pytest -q` → **197 passed, 15 skipped**. The skipped tests are the Firestore-emulator variants: the emulator can't be downloaded in this workspace because dl.google.com is blocked.
- `uv run ruff check .`, `ruff format --check .` → clean. `uv run mypy` (strict) → no issues in 28 files.
- Mutation check: disabling conflict detection in the in-memory store makes `test_concurrent_submit_only_one_wins` fail (it passes on the real code).
- Smoke test: `uvicorn` started locally; `/health` and `POST /settings/pause` responded as expected.
- **Not yet observed:** the GitHub Actions run, including the Firestore-emulator job and gitleaks. Check the repo's Actions tab after the push.

## Evidence classes
- Fixture/mocked: all M01 tests (in-memory store, synthetic data). Live: none. No network calls in tests.

## M00 record

### M00 verdict: `DESIGN_READY_WITH_CONDITIONS`

The architecture, persistence choice, security model and cost envelope are settled enough to start M01. The conditions are:
1. You approve ADR-0002 (Firestore) and the other ADRs.
2. The discovery slice starts with Greenhouse/Lever boards only. Bank portals stay `DISCOVERY_ONLY` with prepared manual apply.
3. GCP use waits for the M07 plan. Check the trial credit's 90-day expiry date now.
4. Gmail OAuth is designed for 7-day re-consent until a durable setup is proven in M04.

## Owner inputs received (2026-12-13)

| Input | Value |
|---|---|
| Resume | `Garvit_Prasad_Dec_2026.pdf`. **Not committed**; it goes to `config/private/` locally. |
| Target roles | Backend / SDE II: Java 21, Spring Boot, Kafka, distributed systems. Secondary: AI-agent engineering (ADK, MCP, RAG) and full-stack TS/React. **Blockchain dropped from focus**: not on the resume. |
| Experience | About 2.5 yrs full-time (Jun 2024–present) plus internships |
| Notice period | 30 days |
| Compensation | ≥ ₹20 LPA |
| Location | Pune base. Open to anywhere, including relocation and remote outside India. |
| Budget | ₹500–₹1,000/month target confirmed. GCP free-trial credit of about ₹28k, likely $300 valid 90 days; verify the start date. |
| Company list | Delegated to Claude. 18 investigated plus about 110 proposed; see `config/`. |

## Artifacts produced

| File | Purpose |
|---|---|
| `docs/research/M00_PORTAL_FEASIBILITY.md` | 18 employers: careers URL, ATS evidence (PRIMARY/SECONDARY), permission status, blockers |
| `docs/research/M00_GCP_COST_AND_INFRA.md` | Region and model availability, prices, 3 cost scenarios, Firestore vs Cloud SQL, controls, decisions |
| `scripts/cost_model.py` | Reproducible cost calculation |
| `docs/adr/0001…0006` | Architecture, persistence, auth isolation, browser/handoff, approvals/idempotency, LLM cost |
| `docs/security/THREAT_MODEL.md` | 12 threats with controls, plus an authorization matrix |
| `docs/IMPLEMENTATION_PLAN.md` | Milestones, acceptance criteria, vertical slice, next task |
| `config/companies.registry.yaml` | Registry scaffold with the 18 audited rows |
| `config/targets.proposed.csv` | About 110 proposed employers, all `UNVERIFIED` except the 18 |
| `.gitignore`, `.env.example`, `README.md` | Repo hygiene; secrets and PII excluded |

## Tests
None. M00 is research only. `python3 scripts/cost_model.py` was **executed** and its output is in the cost doc.

## Evidence classes
- **Live:** none. No accounts, logins or form interaction.
- **Read-only public fetch:** Greenhouse, Lever and Ashby listing APIs and public job pages, via a web-fetch tool (often cached copies dated 2026-10-25 to 2026-12-12), plus web search on 2026-12-13.
- **Fixtures / mocked:** none yet.

## Key findings
- Greenhouse is confirmed for Stripe, Coinbase, Databricks and GitLab via the public API. It is also PRIMARY for Razorpay, PhonePe, Postman and Groww (EU), but their API tokens are unverified.
- Lever is confirmed for CRED.
- Morgan Stanley uses Workday (`ms.wd5`); Microsoft uses Eightfold; Atlassian uses iCIMS; JPMC appears to use Oracle ORC (secondary evidence).
- **Goldman Sachs careers host disallows robots for the fetcher.** Discovery there is manual import or alerts only.
- Candidate-side **application** APIs (Greenhouse, Lever) need employer keys. Automated applying is not in scope without per-portal review.
- Compute and DB cost is about ₹0 at your volumes. The LLM is the budget driver. The Gemini 3.8 Flash intro price ends 2026-12-31.

## Blockers
- The cloud workspace can't reach ATS APIs or download the Firestore emulator. Fixtures and emulator tests run on your Mac or in CI.
- No `main` branch exists yet. Creating or merging it needs your approval.

## Pending owner decisions
1. Review M01. Approve creating `main` from the reviewed branches.
2. GCP: confirm a personal billing account and the trial start date, and choose a project ID (`career-agent-dev`?). No provisioning before M07.
3. Dedicated Gmail account: create it when we reach M04, not now.

## Next task
**M02: discovery and canonicalization.** Greenhouse and Lever adapters, normalization, dedup, closed-job detection, SSRF guard, manual import. Needs recorded feed fixtures: a small script you run on your Mac (read-only public GETs) to capture them.

## Cost notes
No GCP spend. No paid services used.
