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

## Amendment 2026-12-15b (owner): reaching the form
When the window lands on a job page rather than the form (e.g. coinbase.com careers pages), it takes at most 3
validated steps: (1) open an embedded form whose source is on an allowed host; (2) click a plainly labelled
"Apply" control; (3) ask Gemini which visible control leads to the application. The model sees only control
labels and link destinations (no field values, no screenshots); code re-checks its pick: never form buttons,
submit, sign-in/up, accept/consent, payment, social or download controls; links only to allowed hosts. It never
navigates away from a page with form fields (e.g. sign-in). Greenhouse postings open the form URL first
(`/embed/job_app?for=<board>&token=<id>`) and fall back to the posting page. Screenshots are not sent to the model:
they would contain the owner's filled-in personal data.

## Amendment 2026-12-15c: fills are pinned to the checked page
CI caught a race: the site check happened, the page navigated to another site, then a fill ran on the new page.
Fills now act on element handles taken after the site check (a handle belongs to one document, so a navigation
makes the action fail instead of typing elsewhere), the site is re-checked before each field, and the pass stops
at the first sign of a different site. Test: a page that jumps to another host on the first keystroke; the other
page receives nothing (fails on the previous code 3/3).
