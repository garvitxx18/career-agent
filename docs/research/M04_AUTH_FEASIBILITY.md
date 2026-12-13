# M04 authentication feasibility

Prepared 2026-12-13. Evidence classes are labelled: **fixture/mocked** (executed here), **live** (owner-run, pending).

## What was built

| Piece | Module | Notes |
|---|---|---|
| Secret store | `auth/secrets.py` | Keychain (`keyring`) locally; in-memory for tests. Secret Manager adapter deferred to M07. |
| Gmail OAuth | `email/gmail_auth.py` | Desktop client, `gmail.readonly`, offline + `prompt=consent`; 7-day Testing expiry assumed, reminder at day 6. |
| Gmail reader | `email/gmail_reader.py` | REST via `AuthorizedSession`; history cursor; expired history id → bounded rescan. |
| Classifier | `email/classify.py` | Verification first (never to model, never stored), rules for ATS mail, optional model fallback on redacted text. |
| Ingest | `email/ingest.py` | Idempotent per message id; cursor advances only after the whole batch is handled. |
| Verification broker | `auth/verification.py` | Challenge bound to portal, sender domains, link hosts, time window; stale/duplicate/ambiguous/expired handling; one-time consume. |
| Auth broker | `auth/broker.py` | State machine per charter §7; no registration without approval; no reset; lockout after 3 bad logins. |

## Mocked matrix (charter §7) — executed 2026-12-13, `tests/unit/test_auth_broker.py`, `test_email.py`

| Case | Result |
|---|---|
| Policy blocked | no portal call |
| Existing session | reused, no login |
| Expired session | login, session refreshed |
| Registration without approval | human handoff |
| Account existence unknown | human handoff, never registers |
| Approved registration + email code | authenticated; password generated, stored only in secret store |
| Stale mail / wrong sender | ignored → `verification_pending` → human |
| Two different codes | `AMBIGUOUS` → human |
| Duplicate delivery of same code | accepted once; consume is one-time |
| Code after window | `EXPIRED` |
| Link to look-alike host | `REJECTED` |
| CAPTCHA / MFA / portal lock / unexpected page | human handoff, one attempt only |
| Terms on registration | human handoff |
| Portal says account exists | human; no password reset |
| Bad password ×3 | locked until owner review; no 4th attempt |
| Two portals in parallel | separate passwords and sessions |
| Crash right after register click | next run: `registration_outcome_unknown`, never registers twice |
| Credential redaction | results, account docs and email events hold no password, code, link or session |

Seven key guards were deliberately broken one at a time; each break made a test fail.

## Live results

**2026-12-13/14, owner's Mac, mailbox garvitprasad333@gmail.com (also the GCP account), read-only:**
- `authorize`: consent granted for `gmail.readonly` only; token in macOS Keychain; Testing expiry assumed Sun 20 Dec 23:59 IST.
- `poll --days 30` (in-memory, nothing stored): fetched=15, events=15, verification=1.
  14 Google account/billing notices → `OTHER`; 1 Google code email → `VERIFICATION` (body not printed or stored).
  No recruitment mail in the box yet, so recruitment kinds are untested live.
- Finding: every notice was flagged `low_confidence` review. Fix: automated Google account/billing senders are
  classified `OTHER` without review; recruitment rules run first, and a named person at google.com is not
  treated as a notice.
- Setup note: two OAuth clients were downloaded (different project numbers); the owner kept the one in
  `career-agent-dev-gp27` (the client used in the live run starts with project number 52173316842).

## Live plan (owner-approved steps only)

1. **Gmail read-only** — done 2026-12-14 (above).
2. **Reauth** — after day 7, confirm `poll` reports reauthorization needed and `authorize` restores it.
3. **No portal accounts are created in M04.** Real portal sign-in arrives with the browser executor (M05), and
   each portal account requires a separate owner approval naming the portal, plus its terms review.

## Limits

- Testing-mode OAuth means weekly reauthorization. Publishing a personal app with a restricted Gmail scope would
  need Google verification; not pursued.
- Sender-domain rules are a starting set; unknown ATS senders fall to the model or `OTHER` + review.
- Company/job correlation is best-effort (domain, display name, title overlap) and marks unmatched events for review.
