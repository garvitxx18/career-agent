# STATUS: Career Agent

**Updated:** 2026-12-13 (Asia/Kolkata) · **Milestone:** M06 dashboard + assisted apply built and tested on fake sites; owner trial pending · **Branches:** `main` (M00–M03 merged), `feature/m05-browser` (M05) · **Remote:** `garvitxx18/career-agent` (private)

## M05: browser / form executor (`feature/m05-browser`)

Details: `docs/research/M05_BROWSER_EXECUTOR.md`. Owner decision 2026-12-14: real portals **read-only**; filling and submitting tested only on a local fake portal.

| Delivered | Notes |
|---|---|
| Network guard | Dry run aborts every write request; submit writes only to the posting host while armed; landed-host check after redirects |
| Inspector + mapping | Labels/kinds/required/options, no values; sensitive and declaration fields never auto-answered; work authorization only from owner-configured countries |
| Executor | Multi-step, conditional fields, uploads, combobox, validation; submit bound to plan digest + expiry + kill switch; one attempt; `SUBMISSION_UNKNOWN` never retried |
| Live tool | `scripts/inspect_form.py` (Greenhouse, Lever; Ashby excluded by robots.txt on `/api/`) |

Tests (2026-12-14, cloud workspace): **428 passed, 15 skipped**; 19 browser tests on the fake portal; ruff, mypy --strict clean. 5 deliberate breaks of safety checks were each caught (one only after the dry-run test was strengthened). CI now installs Chromium.
**Evidence class:** synthetic for fill/submit. **Live read-only (2026-12-14):** 4 postings inspected (2 closed GitLab jobs, 1 GitLab form, 1 Lever form with hCaptcha); 11 write attempts by the Lever page blocked; nothing typed or sent. 6 mapping/inspection defects found and fixed (see M05 doc).
Next: owner runs the read-only inspection on 3–5 shortlisted postings; then mapping fixes from what real forms ask, then M06 (durable workflow, approvals, dashboard).

## M06: dashboard and assisted apply (`feature/m06-assisted`)

Owner decision 2026-12-14 (ADR-0008): Apply opens a visible window that fills known fields; the owner does sign-in, CAPTCHA, new questions and Submit. Runbook: `docs/runbooks/DASHBOARD.md`.

| Delivered | Notes |
|---|---|
| Local database | `SqliteStore` (~/.career-agent/state.db), same transaction rules; passes all 30 store/service contract tests |
| Refresh pipeline | `scripts/refresh.py`: discovery → prefilter → capped, cached Gemini match → saved job summaries |
| Assisted window | `browser/assisted.py`: per-site saved sign-in; fills each page as it appears (incl. Workday-style multi-step and button dropdowns); never submits, never types passwords, never overwrites the owner; fills only on the posting's site; detects confirmation |
| Dashboard | `scripts/dashboard.py` on 127.0.0.1: jobs inbox (top / held / all), job detail, add a job by link, Apply, applications, "Did you submit it?", mode switch, stop switch; CSRF + origin check; all job text escaped |
| Policy | `ASSISTED_FILL` action; evidence = confirmation page or owner's "I submitted it" |

Tests (2026-12-14): see the M06 PR; all synthetic (fake Workday-style and Greenhouse-style sites; fake window for dashboard tests). Mutation checks: 13 safety rules, all caught (password rule only after a new test).
Pending owner: run refresh + dashboard, try Apply on 1–2 real jobs (you submit).
Not yet: Gmail-based confirmation for applications closed without a confirmation page; per-job "Why us?" drafts; Workday companies in the registry (add via "Add a job" needs the company in the registry first).

## Owner rule: sponsorship (2026-12-14, `feature/sponsorship-rule`)
Any job outside India → "Yes, I will require sponsorship"; India → "No". Job countries are read from the posting's location in the listing API; unknown or India+other mixes go to the owner. 18 tests; 2 mutants caught.

## Answer bank (2026-12-14, merged in PR #9)

Owner asked for a questionnaire of standing answers. Delivered as a fill-in template (`config/answer_bank.template.yaml`) that the owner completes locally in git-ignored `config/private/answer_bank.yaml`, so personal and sensitive answers never pass through chat or Git. Deterministic rules map questions to keys; optional Gemini fallback returns a key only (never sees values, never used for sensitive/declaration questions). Runbook: `docs/runbooks/ANSWER_BANK.md`.
Tests: 32 unit + 1 fake-portal e2e; 8 mutants caught (2 only after adding tests). Pending owner: fill the bank, run `check`, re-run the inspection.

## M04: authentication feasibility (`feature/m04-auth-email`)

Details: `docs/research/M04_AUTH_FEASIBILITY.md`. Runbook: `docs/runbooks/GMAIL.md`.

| Delivered | Notes |
|---|---|
| Secret store | Keychain locally (`keyring`); tests use memory |
| Gmail read-only | OAuth Desktop client, `gmail.readonly`; Testing-mode 7-day expiry with a day-6 reminder; `scripts/gmail_auth.py authorize/status/poll` |
| Email classifier | Verification mail goes only to the broker (no model, nothing stored). Rules cover received, rejection, interview, assessment and job alerts; a model fallback runs on redacted text. Events store no bodies, codes or links. |
| Ingest | History cursor, bounded rescan when the history id expires, idempotent per message, cursor moves only after the whole batch |
| Auth broker + verification broker | Charter §7 state machine; mocked matrix of 18 cases incl. crash-after-register and parallel portals |

Tests (2026-12-13, cloud workspace): **409 passed, 15 skipped** (emulator variants run in CI); ruff, mypy --strict clean. 7 deliberate breaks of safety guards were each caught.
**Evidence class:** auth matrix mocked. **Live (2026-12-14):** Gmail read-only authorized; dry-run poll fetched 15 messages (14 account notices → OTHER, 1 → VERIFICATION, no recruitment mail yet). No portal accounts were created.
Owner: re-run `authorize` by Sun 20 Dec 23:59 IST (weekly while the app is in Testing).
Next: M05 browser/form executor against synthetic portals.

**Updated:** 2026-12-13 (Asia/Kolkata) · **Milestone:** M02 complete (synthetic fixtures); real-feed fixtures pending your capture run · **Branches:** `main` (= M00+M01, approved 2026-12-13), `feature/m02-discovery` (M02) · **Remote:** `garvitxx18/career-agent` (private)

## M02: discovery and canonicalization

| Area | Delivered |
|---|---|
| Egress | `adapters/discovery/http.py` `SafeFetcher`: https only; allowlist of 4 documented listing-API hosts; every resolved IP must be public (blocks private, loopback, link-local/metadata, CGNAT); no redirects; 20 s timeout; 8 MiB cap; 1 req/s/host; errors map to the charter §6 taxonomy |
| Adapters | Greenhouse (list + single; requisition-aware grouping; escaped-HTML to text, scripts dropped); Lever (paginated; workplaceType; lists); Ashby (unlisted filtered). Posting URLs are kept only when their host is the company's or the ATS's known host. |
| Canonicalization | `workflows/discovery.py`. Canonical key = real employer requisition, else ATS job group, so one requisition posted in N cities becomes 1 job with N sources. Provenance per source. `first_seen_at` is kept separate from `employer_posted_at`. Content-hash revisions; reopen; repost flag via fingerprint. |
| Closure safety | Closed only after **2 consecutive successful** runs without the job. Fetch errors never count. **Suspicious runs** (empty feed with ≥3 previously open, or <50% of ≥10) skip all closures. |
| Manual import | Known ATS URLs and `?gh_jid=` on registry hosts are fetched from the official API. Restricted portals (GS: robots-disallowed) are recorded from **your metadata, with no fetch**. Unknown hosts or tenants go to `pending_companies` (Tier C). http, credentials in the URL and bad hosts are rejected. |
| Policy | Every fetch is gated by the policy engine (kill switch plus `DOCUMENTED_PUBLIC_API` only). |
| API | `GET /jobs`, `GET /jobs/{id}`, `POST /jobs/import`, `POST /discovery/run/{company_id}` |
| Owner tool | `scripts/capture_fixtures.py` / `make capture`: records trimmed real feeds and probes the Razorpay, PhonePe and Postman tokens |
| Design note | Job sources are embedded in the job document (`sources[]`) rather than a separate `job_sources` collection. This is one read per job on Firestore and stays well under the 1 MiB document limit. |

### M02 test results (executed 2026-12-13, cloud workspace)
- `uv run pytest -q` → **259 passed, 16 skipped**. The skips are 15 Firestore-emulator variants (run in CI) and 1 recorded-fixture test waiting for your capture.
- Fixture suites: **3 synthetic** (Greenhouse, Lever, Ashby; schema-faithful with adversarial cases). **Recorded real-feed suites: 0 so far.** The workspace cannot reach the ATS APIs (DNS blocked); the capture script was dry-run and failed safely with `RETRYABLE_READ_ERROR`.
- Mutation checks: closing after 1 miss is caught by 1 failing test; removing the suspicious-feed guard is caught by 2 failing tests.
- ruff, ruff format and mypy --strict (35 files) are clean.
- **Evidence classes:** all M02 results are synthetic or mocked. No live fetches.

### Exit criteria vs charter §13 (M02)
- ≥3 permitted feed adapter fixture suites: **met with synthetic fixtures**. Recorded suites follow your `make capture`.
- Duplicate, closed and stale tests; manual import; source provenance: **met**.

## M03: matching and resumes (done, merged; owner confirmed working)

| Done | Notes |
|---|---|
| GCP dev project `career-agent-dev-gp27` (owner) | Billing linked; Vertex AI and Budget APIs on; ₹1,000/month alert budget (credits excluded); ADC via `gcloud auth login --update-adc`. Vertex data caching **disabled** (confirmed 2026-12-13, operation done=true). The trial-era account was closed, so the owner moved to a new paid account with ₹27,732 credit (expires 2027-03-14). |
| LLM gateway + live smoke test | 3 models available on the global endpoint; injection resisted; Flash-Lite ≈ $0.0002/call. See `docs/research/M03_GEMINI_SMOKE.md`. |
| Candidate profile | `domain/profile.py`: versioned facts with ids, dates validated, full-time months computed (30), work authorization never defaulted. The real profile is in git-ignored `config/private/`; a fictional example is in `config/` and `tests/fixtures/`. |
| Pre-filter | Title include/exclude, experience bounds (≥4 y review, >5 y skip), location/remote restrictions, work-authorization mentions, INR floor, excluded companies, unverified URLs. |
| Match | The model gives per-category ratings with fact ids. The score is computed in code (40/25/20/10/5). Fake ids are dropped, uncited ratings clamped to 50, experience clamped to stated requirements. Must-have not met → REVIEW. Results cached by (job content, profile digest, prompt version, model). |
| Eval script | `scripts/match_eval.py`: live discovery → pre-filter → Gemini match on the owner's Mac, capped by `--max-llm`. |

Tests (2026-12-13, cloud workspace): **305 passed, 16 skipped**; ruff, mypy --strict clean. A bug found by a test and fixed: "4.5 years" was parsed as 4; the review threshold is now inclusive.
Next: resume content model + deterministic PDF renderer + claim validator; golden job set from live runs.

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
- GitHub's default branch is still `feature/m00-feasibility`. Switch it to `main` in Settings → General → Default branch.

## Pending owner decisions
1. Review M02 and approve merging `feature/m02-discovery` into `main`.
2. GCP: confirm a personal billing account and the trial start date, and choose a project ID (`career-agent-dev`?). No provisioning before M07.
3. Dedicated Gmail account: create it when we reach M04, not now.

## Next task
1. **You:** run `make capture` on the Mac and share `tests/fixtures/recorded/capture_summary.json` (no secrets in it), then commit the recorded fixtures on `feature/m02-discovery`.
2. **Me:** update the registry from the probe results (Razorpay, PhonePe, Postman tokens).
3. **M03:** candidate profile from your resume (git-ignored), deterministic pre-filter, ADK match agent, truthful resume generation. This needs a Vertex AI decision: either local fakes only until M07, or your approval for a small dev project to call Gemini.

## Cost notes
No GCP spend. No paid services used.
