# M00 — GCP Cost and Infrastructure Plan

**Prepared:** 2026-12-13 · **No resources were created.** All prices are official list prices in USD, fetched Oct–Dec 2026. Numbers are reproducible with `python3 scripts/cost_model.py`. INR uses an **assumed** rate of ₹88/USD.

## 1. Your credit: what the "₹28,000" probably is, and its limits

A ₹28,000 balance on a new account matches the **Google Cloud Free Trial: a $300 Welcome credit valid for 90 days**. Constraints that matter here:

- **It expires 90 days from signup**, and the trial period cannot be paused or extended. If you don't upgrade to a paid billing account before the 90 days pass or the $300 runs out, the trial billing account is closed and its projects' resources are stopped. There is a 30-day grace period.
- Upgrading to a paid account keeps the unused credit until the original expiry. After that, usage beyond credit and free tier is billed.
- The credit **cannot** be used for the Gemini Developer API (AI Studio) or for partner models served as managed APIs. It also blocks quota increases. **Vertex AI Gemini is a Google model and is not on that exclusion list.** This is another reason to call Gemini through Vertex AI, not AI Studio keys.

**Owner action:** check the trial start date in Billing → Overview. If it started a while ago, much of the 90-day window may have passed. Treat the credit as a **runway for M07–M08, not a monthly budget.** The ₹500–₹1,000/month target is what has to hold afterwards.

## 2. Region and model availability

| Need | Finding | Decision |
|---|---|---|
| Cloud Run in Mumbai | `asia-south1` is **Tier 1** for Cloud Run pricing | Run compute in `asia-south1` |
| Firestore in Mumbai | Mumbai is listed as a Firestore location | DB in `asia-south1` |
| Gemini models | **Gemini 3.8 / 3.7 Flash**: an Oct–Dec 2026 developer forum post reports only **Global and us-central1** endpoints, no India endpoint. **Gemini 3.5 Flash-Lite**: a forum post reports Global, US/EU multi-regions **and asia-south1**. Google's docs say model endpoints don't guarantee in-region ML processing. | Use the **global endpoint** by default. Optionally pin Flash-Lite to `asia-south1` if residency matters. **Verify in the console in M07**, since the evidence is from forum posts quoting the docs. |
| ADK | `google-adk` **2.16.1** on PyPI (Python ≥3.11; fastapi ≥0.133, pydantic ≥2.12, google-genai ≥2.34; MCP is an optional extra) | Pin in M01 |
| Playwright | `playwright` **1.66.0** on PyPI | Pin in M01 |

## 3. Unit prices used

| Item | Price (USD) | Free tier |
|---|---|---|
| Cloud Run jobs / instance-based | $0.000018 per vCPU-s, $0.000002 per GiB-s; 1-minute minimum per instance | 240,000 vCPU-s + 450,000 GiB-s per month per billing account |
| Cloud Run request-based | $0.000024 per vCPU-s (active), $0.0000025 per GiB-s, $0.40 per 1M requests | 180,000 vCPU-s, 360,000 GiB-s, 2M requests per month |
| Firestore | reads $0.03 per 100k, writes $0.09 per 100k, deletes $0.01 per 100k | per day: 50k reads, 20k writes, 20k deletes, 1 GiB stored. Applies only to **one (default) database per project**. |
| Cloud SQL Postgres db-f1-micro | $0.0105/h ≈ $7.67 per month + SSD ≈ $0.17 per GiB-month | None. **Shared-core is not covered by the Cloud SQL SLA.** |
| Cloud Tasks | $0.40 per 1M operations | First 1M per month free |
| Cloud Scheduler | $0.10 per job per month | 3 jobs per billing account |
| Secret Manager | ≈$0.06 per active version-month; $0.03 per 10k accesses | 6 versions, 10k accesses |
| Gemini 3.5 Flash-Lite | $0.30 in / $2.50 out per 1M tokens | — |
| Gemini 3.8 Flash | $0.75 / $3.75 (intro, **to 2026-12-31**), then **$1.50 / $7.50 from 2027-01-01** | — |

## 4. Monthly scenarios (output of `scripts/cost_model.py`)

Assumptions:
- A deterministic pre-filter (title, location, seniority, salary signals) runs before any LLM call.
- Matching uses about 5k input and 0.8k output tokens per job.
- Tailoring a resume and mapping its form uses about 12k input and 3k output tokens per application.
- The browser worker runs at 2 vCPU / 4 GiB for 5–8 minutes per application.

| Scenario | Infra | LLM: Flash-Lite | LLM: 3.8 Flash (2027 price) | Total (Flash-Lite) | Total (3.8 Flash, 2027) |
|---|---|---|---|---|---|
| LOW: 20 jobs/day LLM-screened, ~1 app/day | $0.80 | $2.43 | $9.31 | **≈ ₹285** | ≈ ₹890 |
| MED: 60 screened, 3 apps/day | $1.02 | $7.30 | $27.95 | **≈ ₹730** | ≈ ₹2,550 |
| HIGH: 150 screened, 10 apps/day | $3.51 | $19.08 | $72.90 | ≈ ₹1,990 | ≈ ₹6,720 |
| *Add if Cloud SQL is chosen* | +$9.37 | | | +≈ ₹825 | |

Infra here means Cloud Run beyond the free tier, Firestore, Scheduler, Secrets, plus an allowance for GCS, logs and Artifact Registry.

**Takeaways**
1. **Compute and database are essentially free** at your volumes, provided min-instances stays at 0 and Firestore is used. The LLM bill is the budget.
2. To stay within ₹500–₹1,000:
   - use **Flash-Lite for screening** and reserve the larger Flash model for resume tailoring only;
   - keep the pre-filter strict;
   - cache match results per (job content hash, profile version).
3. **Cloud SQL alone would eat most of the budget** (₹825/month always on, with no SLA on that tier). That drives ADR-0002.
4. The Gemini 3.8 Flash intro price ends in 18 days. Budget against the 2027 price.

## 5. Firestore vs Cloud SQL

| Criterion | Firestore (Native, asia-south1) | Cloud SQL Postgres (f1-micro) |
|---|---|---|
| Fixed cost | ₹0 within free quota | ≈ ₹825/month |
| Uniqueness `(candidate, company, requisition)` | Deterministic document ID + `create()` in a transaction (fails if it exists) | UNIQUE constraint |
| Transactions and locks | Serializable transactions; lease docs with TTL for per-application locks | Row locks, SELECT … FOR UPDATE |
| Reporting | Weak: export to BigQuery or compute in the app | Strong SQL |
| Local dev | Firestore emulator (needs Java). Charter's SQLite/Postgres option for throwaway fixtures. | Docker Postgres |
| Ops | Serverless | Instance patching windows; no SLA on shared core |

→ **Recommendation: Firestore** (ADR-0002), behind a repository interface so it could be swapped later. Revisit if reporting needs outgrow it.

## 6. Cost and quota controls (design)

- **Billing budget** with alerts at 50/90/100%. A budget alerts; it **does not cap** spend (charter §11).
- An optional Pub/Sub budget notification wired to the **global kill switch** (application pause), which is safer than auto-disabling billing.
- App-side hard caps: LLM tokens per day, LLM-screened jobs per day, browser sessions per day, applications per day (initially 0 real submissions).
- Cloud Run: `min-instances=0` everywhere; browser worker `concurrency=1`, `max-instances=1`; request timeouts bounded.
- Vertex AI: per-request `max_output_tokens`; response-schema constrained outputs; caching keyed on content hash.
- Logs: structured and redacted; exclusion filter for debug logs; default retention.

## 7. Resource plan (to be proposed as Terraform in M07; nothing created now)

Project `career-agent-dev` (ID availability unknown) in `asia-south1`, containing:
- Cloud Run: `api` (FastAPI), `worker` (workflow steps), `browser` (Playwright, isolated identity), Cloud Run Job `discovery`
- Cloud Tasks queues: `workflow`, `browser`
- Scheduler: discovery and Gmail poll (≤3 jobs to stay free)
- Firestore (default DB)
- GCS private bucket (resume artifacts, lifecycle-deleted)
- Secret Manager
- Artifact Registry
- Vertex AI API
- Gmail API

Service accounts: `sa-api`, `sa-worker`, `sa-browser`, `sa-auth-broker`, each least-privilege. No user-downloaded keys. The IAM matrix goes in the M07 plan.

## 8. Decisions needed from you

| # | Decision | Recommendation |
|---|---|---|
| D1 | Billing: does the trial credit's billing account belong to a **personal** Google account, separate from any work or Gita Saarthi project? | Required |
| D2 | Project ID(s) | `career-agent-dev` now; prod later only if needed |
| D3 | Region | `asia-south1`; Gemini via the global endpoint |
| D4 | Monthly target after the credit | ₹500–₹1,000 (confirmed by you on 2026-12-13) |
| D5 | Persistence | Firestore (ADR-0002) |
| D6 | Model | Flash-Lite for screening, the larger Flash for tailoring |

## Sources

- Free Trial: https://docs.cloud.google.com/free
- Cloud Run pricing: https://cloud.google.com/run/pricing
- Firestore pricing: https://cloud.google.com/firestore/pricing
- Cloud SQL pricing: https://cloud.google.com/sql/pricing
- Cloud Tasks pricing: https://cloud.google.com/tasks/pricing
- Cloud Scheduler pricing: https://cloud.google.com/scheduler/pricing
- Secret Manager pricing: https://cloud.google.com/secret-manager/pricing
- Vertex AI generative pricing: https://cloud.google.com/vertex-ai/generative-ai/pricing
- Model locations: https://docs.cloud.google.com/vertex-ai/generative-ai/docs/learn/locations
- Forum reports on India endpoints: https://discuss.google.dev/t/gemini-flash-on-vertex-ai-india-region-availability-and-latency-for-real-time-voice-agents/398735 and https://discuss.ai.google.dev/t/request-gemini-3-5-flash-lite-on-a-taiwan-asia-east1-regional-endpoint/190679
- PyPI (queried 2026-12-13): google-adk, playwright
