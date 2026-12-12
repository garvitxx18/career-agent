# ADR-0005: Policy engine, approvals and submission idempotency

- **Status:** Accepted by owner, 2026-12-13

## Decision

### Policy engine (deterministic, no LLM)
`policy.evaluate(action, context) -> Allow | Deny(reason) | RequireApproval(binding)`. The inputs are:
- the global mode (`DISCOVERY_ONLY` default, `ASSISTED`, `AUTHORIZED_AUTO`);
- the per-company and per-portal policy record;
- the kill switch;
- daily limits (initially **0 real submissions**; the proposal after the pilot is at most 3 per day);
- job freshness;
- unresolved human challenges.

The model can neither call nor change it.

### Approval binding
An approval record stores:
- `job_snapshot_hash`, `requisition_id`
- `profile_version`
- `answer_set_hash`
- `resume_sha256`
- `destination_host`
- `adapter_version`, `policy_version`
- `allowed_operation` (`fill_draft` | `submit`)
- `expires_at` (default 24h)
- `used_at`

It is **one-time use**. Any change to the bound inputs invalidates it.

### Execution-time checks
Inside the submit step, in this order:
1. Kill switch.
2. Approval valid and unused (transactionally mark used).
3. Policy re-evaluation.
4. Job still open: fresh fetch.
5. Destination host matches the registry allowlist.
6. Resume hash matches.

Any failure → `POLICY_BLOCKED`. Nothing is sent.

### Submission state
- `SUBMITTING` is written **before** the final click, with an idempotency key.
- A crash or timeout after that point → `SUBMISSION_UNKNOWN`. That state is **never retried automatically**. Reconciliation checks the portal status page (if permitted) and confirmation emails. Unresolved cases go to manual review.
- `SUBMISSION_CONFIRMED` requires evidence: a portal receipt ID or a confirmation email message ID.

### Delivery semantics
Cloud Tasks and ADK resumptions are at-least-once, so every handler is replay-safe via `task_runs/{idempotency_key}` (ADR-0002).

## Consequences
- Duplicate or unauthorized submission becomes a testable invariant: 100% in the M06 test suite.
