# ADR-0002: Firestore (Native mode) as the single canonical database

- **Status:** Proposed (M00), 2026-12-13. Needs owner approval (decision D5).

## Context
Charter §3 asks for one canonical production DB and a decision before persistence is implemented. The cost model (`docs/research/M00_GCP_COST_AND_INFRA.md` §4–5) shows Cloud SQL f1-micro at about ₹825/month always-on with no SLA. That is most of the ₹500–₹1,000 target. Firestore is ₹0 inside its daily free quota at every modeled volume.

## Decision
Use **Firestore Native mode, default database, `asia-south1`**, behind repository interfaces in `persistence/`.

How each integrity requirement is met:

| Requirement | Firestore implementation |
|---|---|
| Unique `(candidate_id, company_id, requisition_id)` | Application document ID = `sha256(candidate|company|requisition)`. Creation uses `create()` inside a transaction, which fails if the document already exists. |
| Per-application lock | `locks/{application_id}` document with `holder`, `lease_expires_at`, and a heartbeat. Acquire and release are transactional. Expired leases are reclaimable. |
| Idempotent task handlers | `task_runs/{idempotency_key}`, written in the same transaction as the state transition. |
| Outbox | `outbox/{id}` written in the state-transition transaction. A dispatcher enqueues to Cloud Tasks and marks it sent. |
| Approval binding | The approval document stores hashes of the job snapshot, profile version, answer set, resume, destination and adapter version, plus an expiry. It is re-checked inside the submit transaction. |
| Audit | Append-only `audit_events`. |

**Local development:** the Firestore emulator for integration tests. Pure unit tests use an in-memory repository implementation.

## Alternatives considered
- **Cloud SQL Postgres:** strong relational integrity and SQL reporting, but a fixed cost and shared core without an SLA. Revisit if reporting needs grow. The repository interface keeps that migration possible.
- **SQLite on Cloud Run:** rejected, because Cloud Run storage is ephemeral (charter §11).
- **Both databases:** rejected by the charter without a requirement.

## Consequences
- Reporting (conversion funnels, cost per submission) is computed in the app or exported later.
- The Firestore emulator needs a Java runtime on the dev Mac.
- Query patterns must be designed for indexes up front (due tasks, job state, company).
