# ADR-0008: Assisted fill (owner submits)

Status: Accepted by the owner, 2026-12-14 ("let's build it now for me").

## Context
Fully automatic submission needs per-portal permission evidence (charter §5/§6), which no portal has yet, and
real forms add CAPTCHAs (GitLab's Greenhouse form gained a reCAPTCHA between two inspections). Workday, Oracle and
iCIMS need an account per employer. The owner wants: a dashboard suggests jobs; Apply opens a window that fills
most details; the owner handles CAPTCHA, sign-in and new questions and clicks Submit.

## Decision
Add policy action `ASSISTED_FILL`, allowed when: not paused; mode is ASSISTED (switched by the owner in the
dashboard); company known and its automation permission is not DENIED; destination is the posting's own site.
The window is a visible, local browser with a saved profile per site. It:
- fills only empty fields, only on the posting's site; a field it filled is never touched again (owner edits and
  deletions are left alone); a field that failed is retried up to 3 times while it stays empty;
- waits, without using up retries, while a large pop-up covers the form, and says what is in the way;
- never clicks Submit/Next/any button, never types a password, never creates an account. Single exception
  (owner request 2026-12-14): on a cookie banner it clicks the privacy-preserving choice (reject / necessary only),
  never Accept; a banner offering only Accept is left to the owner;
- records SUBMISSION_CONFIRMED only from a confirmation page seen in the window, or the owner's "I submitted it";
- after a window closes without confirmation, the owner must answer before the application can be reopened.

AUTHORIZED_AUTO stays off and cannot be enabled from the dashboard.

## Consequences
- Works on Greenhouse, Lever, Ashby (owner's browser, not a crawler) and Workday-style sites added to the registry.
- `UNKNOWN` automation permission no longer blocks *filling in the owner's own window*; it still blocks any
  system submission (SUBMIT) and draft filling without the owner present (FILL_DRAFT).
- Saved sign-ins (browser profiles) are credential-equivalent: stored under ~/.career-agent/browser-profiles (0700).

## Amendment 2026-12-15 (owner)
- Questions with no saved answer: Gemini drafts an answer from the owner's profile facts only (no contact
  details sent), citing fact ids; text drafts must pass the resume truthfulness check (no new numbers, tools,
  employers); option questions may only pick an offered option. Never used for sensitive questions,
  declarations, work authorization/visa, salary, dates, counts of years, contact details, links, relocation,
  location or previous-employment questions. Drafts are filled with a blue outline and listed on the
  application page; the owner reads them before clicking Submit. `--no-gemini-answers` turns this off.
- The Gemini "which saved answer is this?" matcher (key only) is on in the Apply window.
- Resume: attached unchanged by default (config/private/resume.pdf if present, else the profile in its original
  order). Per-job tailoring only with `--tailor-resume`.
- Jobs requiring more than 3 years are skipped (owner profile: max_required_years: 3).
