# ADR-0007: LLM gateway on google-genai; ADK reserved for multi-step tool use

- **Status:** Proposed, 2026-12-13. Needs owner acknowledgement because it refines the charter's "Google ADK" baseline.

## Context
Matching, evidence selection and resume phrasing (M03) are **single-shot structured calls**: candidate facts + job text in, schema-validated JSON out. They use no tools, no multi-turn state and no agent loop. ADK (`google-adk` 2.16.1, pinned in the `agents` extra) adds a runner, a session service and a large dependency tree. Its value is orchestrating tool-using agents, which the charter forbids for these steps anyway (§3: the LLM gets no browser, shell, email or credential tools).

## Decision
- All model calls go through `agents/llm.py` `LLMGateway`. It owns redaction, untrusted-data fencing, the policy check (kill switch and daily token budget), schema-constrained output, validation and usage/cost accounting. No prompt or response text is persisted.
- The first backend is `VertexGeminiBackend` (`google-genai` ≥2.34 on Vertex AI, ADC auth, `global` endpoint, temperature 0). This is the same SDK ADK uses underneath, so the gateway can later accept an ADK-based backend without changing callers.
- ADK is used where it adds value: multi-step form interpretation (M05), if deterministic mapping plus single-shot calls prove insufficient. That decision gets its own ADR.
- Vertex AI project settings: in-memory **data caching disabled** (runbook step 5), so prompts containing your facts are not cached for 24 hours. Google's training restriction applies to Vertex AI customer data.

## Alternatives
- ADK `LlmAgent(output_schema=…)` per call: same model behaviour, with more moving parts and session state we would have to keep out of the system of record.
- AI Studio API keys: rejected. Keys are secrets, and the trial credit doesn't cover the Gemini Developer API.

## Consequences
- The charter's stack table should read "ADK for tool-using agents; google-genai via LLMGateway for structured single-shot calls" once the owner acknowledges this.
