# ADR-0006: LLM usage, model tiers and cost guardrails

- **Status:** Accepted by owner, 2026-12-13

## Context
The cost model shows the LLM is the dominant variable cost. Gemini 3.8 Flash's introductory price ends on 2026-12-31 and doubles from 2027-01-01. Gemini 3.5 Flash-Lite costs $0.30 / $2.50 per 1M tokens.

## Decision
1. **Deterministic pre-filter first:** title and role keywords, location and remote rules, seniority band, exclusions, and closed or duplicate checks. Only survivors reach the LLM.
2. **Tiered models (configurable model IDs, verified in M03):**
   - screening and matching → Flash-Lite tier;
   - resume evidence selection and form mapping → Flash tier.

   No fallback model until tested.
3. **Structured outputs** only (response schema → Pydantic), with `max_output_tokens` set. Results are cached by `(job_content_hash, profile_version, prompt_version)`.
4. **Daily token budget** in `system_settings`. The worker refuses LLM steps once it is exhausted (`POLICY_BLOCKED: budget`).
5. **Vertex AI through ADC**, never AI Studio API keys. The free-trial credit doesn't cover the Gemini Developer API.
6. **Minimal payloads:** no contact details, no demographic data, no secrets. Job text is wrapped as untrusted data.

## Consequences
- The LOW and MED scenarios fit in roughly ₹285–₹730/month (see the cost doc).
