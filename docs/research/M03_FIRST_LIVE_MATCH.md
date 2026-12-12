# M03: first live end-to-end run (discovery → pre-filter → Gemini match)

**Date:** 2026-12-13 ~02:42 IST · **Where:** owner's Mac · **Model:** gemini-3.5-flash-lite (Vertex AI, global) · **Evidence class:** LIVE, n = 15 matches
**Command:** `scripts/match_eval.py --max-llm 15` (profile v2)

## Funnel
| Stage | Count |
|---|---|
| Boards fetched | stripe 732, coinbase 245, databricks 802, gitlab 229, cred 6 postings |
| Canonical open jobs | 1,817 |
| Pre-filter | SKIP 1,690 · REVIEW 115 · PASS 12 |
| Sent to Gemini | 15 (12 PASS + 3 REVIEW) |
| Tiers | STANDARD 4 · REVIEW 6 · SKIP 5 · PRIORITY 0 |

Main skip reasons: title excluded (1,117), title not a target role (560), ≥6 years required (13). Each years gate was checked against its evidence sentence (e.g. "8+ years of experience designing… large-scale APIs"); no false years parses were seen in the sample.

## Ranking sanity (owner-visible titles only)
- Top: Stripe Full Stack Engineer (Enterprise Engineering / Developer & End User Experience) ≈ 78–81; GitLab Enterprise Applications Developer, Enterprise AI (Bangalore) 80.5.
- Bottom: GitLab Intermediate Backend Engineer, Pipeline Authoring (Ruby-heavy) 36.0 (T25). The ordering matches the stack fit.

## Defects found by this run → fixed (commit after f2e02da)
1. Skill lines had no ids, so every skills citation was flagged `unknown_fact_ids`. Skill groups are now citable as `S.<category>`.
2. The cost line read the local date while usage is recorded per UTC day, so it printed 0 calls / $0. Fixed via `LLMGateway.usage_today()`. **The actual cost of this run was not captured.** Estimate: 15 × ~$0.001 ≈ ₹1.
3. Identical open jobs (the same Stripe role posted twice) were scored twice. They are now flagged `duplicate_of` and not scored.
4. Stripe location "N/A". Greenhouse `offices` are now used as the fallback location.

## Observations for tuning (not yet changed)
- The registry's confirmed boards are mostly US/EU-heavy: only 12 of 1,817 jobs passed. India-centric boards (Razorpay, PhonePe, Postman, Groww) need their tokens verified (`make capture` probes them).
- No PRIORITY results. Experience is capped at 80 when a posting states no years, so the best achievable is ≈ 87 with near-perfect other categories. This is intentional for now; recalibrate after the golden set.

---

## Run 3 (02:57 IST): work authorization applied + first live tailored resume

**Match (20 calls, $0.064):** 64 foreign-only remote jobs skipped by work authorization; 57 foreign on-site jobs sent to review as `visa_sponsorship_needed`. Top: GitLab Enterprise Applications Developer, Enterprise AI (Bangalore) 82.5 STANDARD; Databricks Software Engineer – Backend 82.0 (REVIEW, visa).

**Defects → fixed in the commit after 229aa83:**
1. 15 of 20 calls went to jobs with two strikes (visa + senior/5+ years); all ended SKIP. `worth_matching` now excludes ≥2 strikes.
2. 2 of 20 answers were discarded for exceeding length limits. Model output is now trimmed, not rejected (match and resume schemas).
3. The model marked "Remote – India eligibility" as unknown because it wasn't told the candidate's location or authorization. These are now given as trusted context (match-v3).

**Resume (gemini-3.8-flash, 6,687 tokens, $0.029):** all employers, dates and metrics correct; 1 line correctly reverted (a new acronym).
4. **Claim inflation not caught by v1 checks:** an attribution phrase ("contributing to") was replaced by a stronger verb ("driving"). New `dropped_attribution` check: hedge/attribution words in the source must survive the rephrase.
5. The summary repeated three bullets and introduced a self-label not in the facts. Summary lines may no longer reuse bullet facts (max 2, under 200 chars), and the instructions forbid labels not in the facts.
6. 2 pages: every bullet was kept. Caps: 5 bullets for employment, 2 per internship, 2 projects (resume-v2).
