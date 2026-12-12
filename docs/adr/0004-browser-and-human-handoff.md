# ADR-0004: Browser execution and human handoff

- **Status:** Accepted by owner, 2026-12-13

## Context
The M00 audit shows that the best-fit employers (GS, JPMC, MS, Microsoft, Atlassian) use Workday, ORC, Eightfold, iCIMS or custom portals. Their automation permission is `UNKNOWN`, and GS disallows robots on its careers host. Greenhouse and Lever document candidate-side **listing** APIs only. Application APIs require employer keys.

## Decision
1. **The default application path is "prepared manual apply."** The system produces:
   - the official URL;
   - a tailored resume PDF;
   - an answer sheet from approved answers;
   - a checklist.

   You apply yourself, then mark the application submitted or let the email classifier reconcile it. This works for every portal on day one.
2. **The browser executor** (Playwright Python, Chromium, `concurrency=1`) is built and tested in M05 **only against local synthetic portals**. Live use requires a per-portal permission record (`portal_policies`) with evidence and your approval.
3. **Adapters** are ATS-level (`GreenhouseHostedForm`, `LeverHostedForm`, `WorkdayTenant`, …) with tenant overrides. They use accessible-role locators and deterministic fills. An LLM fallback maps **sanitized** field labels to answer IDs only. It never generates JavaScript or URLs.
4. **Human handoff:** for CAPTCHA, MFA, unknown fields or declarations, the job moves to `HUMAN_ACTION_REQUIRED`. Locally, the run pauses in a headed browser on the Mac. In the cloud, it is parked, and you resume locally (no public debug port; charter §11).
5. **Diagnostics:** traces and screenshots are off on authenticated or PII pages by default. Approved captures are redacted and expire.

## Consequences
- Value arrives before any portal automation is enabled: discovery, ranking, tailored resumes, tracking.
- Automation is earned per portal, with evidence.
