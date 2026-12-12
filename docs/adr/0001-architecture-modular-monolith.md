# ADR-0001: Modular monolith with isolated browser and credential boundaries

- **Status:** Accepted by owner, 2026-12-13
- **Deciders:** Owner (Garvit Prasad); Claude as principal engineer

## Context
This is a single-user system at low volume: at most tens of LLM calls and a few browser sessions a day. The charter forbids Kafka, Redis, K8s, vector DBs and per-agent microservices in the MVP. Two parts carry materially higher risk than the rest:
- browser automation, which handles untrusted pages, PII uploads and session cookies;
- credentials and verification, which handles passwords, OTPs and the Gmail refresh token.

## Decision
- **One Python codebase** (`src/career_agent`) deployed as **three Cloud Run units**:
  1. `api`: FastAPI control plane, dashboard API, approvals, and the kill switch.
  2. `worker`: deterministic workflow steps (discovery, matching, resume, validation), invoked by Cloud Tasks.
  3. `browser`: the Playwright executor plus the auth broker, **with a separate service account**, no Vertex AI permission and no access to the main DB beyond what it is explicitly given (an application packet in, a typed result out).
- **Discovery** runs as a Cloud Run **Job** on a schedule.
- **ADK** is a library inside `worker` and handles only semantic steps: matching, evidence selection, field mapping. Its tools are typed functions that return status and evidence, never secrets.
- The workflow state machine (charter §9) is **plain deterministic code** over the database. ADK session memory is never the system of record.
- Interfaces between modules are Pydantic models. This keeps a later split into services mechanical.

## Alternatives considered
- **ADK multi-agent with an LLM router for everything.** Rejected: it puts policy-relevant transitions under model control, contrary to charter §3.
- **Separate microservice per agent.** Rejected as cost and ops overhead with no isolation benefit for the reasoning-only agents.
- **Node or Playwright-MCP as the runtime browser.** Rejected for runtime. Playwright MCP is for development testing only (charter §15).

## Consequences
- The minimal vertical slice can run fully locally: discovery (fixtures) → match → resume → prepared manual-apply packet.
- The browser and auth isolation boundary exists from day one, even before any live portal is enabled.
