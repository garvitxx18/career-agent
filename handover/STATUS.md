# STATUS: Career Agent

**Updated:** 2026-12-13 (Asia/Kolkata) · **Milestone:** M00 complete, awaiting your review · **Branch:** `feature/m00-feasibility` · **Remote:** `garvitxx18/career-agent` (private), to be created by you

## M00 verdict: `DESIGN_READY_WITH_CONDITIONS`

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
- `garvitxx18/career-agent` repo not yet created, so nothing is pushed.
- The cloud workspace can't reach ATS APIs directly; fixtures must be recorded from your Mac.

## Pending owner decisions
1. Approve ADRs 0001–0006, especially Firestore (0002).
2. Exclude Deutsche Bank/DWS (current employer)? Include Juspay (former employer)?
3. Prune or extend `config/targets.proposed.csv`.
4. GCP: confirm a personal billing account and the trial start date, and choose a project ID (`career-agent-dev`?). No provisioning before M07.
5. Dedicated Gmail account: create it when we reach M04, not now.

## Next task
**M01-T1:** project scaffold (pyproject with pinned deps, domain models, state machine with transition tests, in-memory repository, CI), on `feature/m01-foundation`, after you review M00.

## Cost notes
No GCP spend. No paid services used.
