# ADR-0003: Authentication broker isolation and Gmail access

- **Status:** Accepted by owner, 2026-12-13

## Context
Portal accounts, passwords, session state and email verification are credential-equivalent. The model must never see them (charter §7, §12).

The Gmail `gmail.readonly` scope is a **restricted** scope. It requires restricted-scope verification unless an exception applies. Google lists exceptions including **personal use** and development/testing environments. Apps in OAuth **Testing** status get authorizations that **expire 7 days after consent**, including refresh tokens. Developer-forum threads from 2026 show owners struggling to publish personal-use apps out of Testing without public branding fields.

## Decision
1. **Auth broker module** (`auth/`) runs only in the `browser` service under `sa-auth-broker` and `sa-browser`. It exposes typed operations: `ensure_authenticated(portal_id, workflow_id) -> AuthResult` and `await_verification(challenge) -> VerificationResult`. Neither returns a secret value.
2. **Secrets:**
   - Portal passwords are generated per employer and stored in **Secret Manager**, one secret per portal account.
   - Locally, the macOS Keychain is used via `keyring`.
   - The DB stores only secret **references**.
3. **Session state:** Playwright `storage_state` is encrypted with a key from Secret Manager (KMS optional, later) and stored in GCS. Each state is bound to `(portal tenant, candidate)` and never shared across employers. Restore behaviour is proved per portal (charter §7).
4. **Gmail:**
   - A dedicated Gmail account that you create.
   - An OAuth client in **your** GCP project, scope `gmail.readonly` only.
   - The refresh token is stored in Secret Manager.
   - **Design for the 7-day Testing expiry from the start:** a reauthorization alert on the dashboard plus a one-click local re-consent script.
   - Separately evaluate whether the personal-use exception lets the app leave Testing. Record the outcome in M04. Don't assume it.
5. **Verification broker:** binds each pending challenge to portal, expected sender domain, recipient and time window. It extracts the code or link inside the broker and never logs or returns it. Links are only followed if their host matches the portal allowlist.
6. **Never automated:** CAPTCHA, SMS or phone, passkeys, interactive MFA, ambiguous SSO, and any terms or consent acceptance. These go to `HUMAN_ACTION_REQUIRED` with a secure handoff.

## Alternatives considered
- **IMAP with an app password:** a broader credential with no scope limits. Rejected.
- **Letting the coding agent or the ADK agent read the inbox:** forbidden by the charter.

## Consequences
- You will re-consent weekly until a durable OAuth setup is proven.
- MVP email ingestion can work from Gmail **filters and labels** you set up, so the poller reads only the `career-agent/*` labels.
