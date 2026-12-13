# M05 browser / form executor

Prepared 2026-12-14. Owner decision (2026-12-14): **real portals read-only, fake portal for everything else.**
Reason: on real forms, typing or uploading can transmit data before Submit (Greenhouse and Lever parse an
uploaded resume immediately), and a test bug could send an application that cannot be withdrawn.

## Design

| Piece | Module | Rule |
|---|---|---|
| Launcher | `browser/launch.py` | Fresh context per run; service workers blocked; no downloads; no traces. |
| Network guard | `browser/guard.py` | READ_ONLY/DRY_RUN abort every POST/PUT/PATCH/DELETE; SUBMIT allows writes only to the posting host and only while armed for the approved click. Main-frame navigation off the host is aborted. |
| Landed-page check | `guard.check_page` | Playwright does not re-route redirects the browser follows, so the executor verifies the landed host after every load, before typing, and before submit. Found by the redirect test. |
| Inspector | `browser/inspect.py` | Fixed JavaScript (never model output). Reads labels, kinds, required, options; skips invisible fields (honeypots). Detects CAPTCHA, password fields, iframe forms. Reads filled/valid booleans, never values. |
| Mapping | `browser/mapping.py` | Ordered deterministic rules. Owner's exact-question answer bank first; then sensitive (EEO, disability, veteran, age, criminal...) and declarations (consent, certify, terms) are never auto-answered; profile fields; work authorization only from owner-configured countries and only on yes/no fields. |
| Executor | `browser/executor.py` | Multi-step walk, re-inspection for conditional fields, fill by stable selectors, validation, submit gate. |

**Submit gate:** approval bound to the plan digest (URL, every answer, resume hash) and an expiry; the kill
switch and policy are checked at execution time; one attempt per run; anything but a confirmation is
`SUBMISSION_UNKNOWN`, never retried. The durable side (approval records, per-application lock, reconciliation)
is M06.

## Synthetic portal tests (executed 2026-12-14, cloud workspace, Chrome for Testing 158)

19 tests in `tests/e2e/test_browser_executor.py`, against `tests/e2e/fake_portal.py` on 127.0.0.1:
inspect-only types nothing; dry-run fill (text, email, select, radio, file upload, ARIA combobox) with a forced
native submit and a script POST both aborted; honeypot untouched; sensitive and consent fields left blank;
conditional visa field revealed and routed to the owner; unknown country never guessed; multi-step form;
unknown required question; CAPTCHA / login / no form / off-host redirect blockers; approved submit sends exactly
once with the exact resume bytes; refusals for wrong digest, expired approval, kill switch, wrong guard mode,
unanswered required fields; changed answers change the digest; no confirmation → `SUBMISSION_UNKNOWN`
(the server did receive it, which is why it must never be retried).

Mutation checks: disabling the write block, the landed-host check, the digest check, the one-attempt rule or
the sensitive-field rule each make a test fail.

## Live read-only inspection (owner-run; pending)

`scripts/inspect_form.py` on 3–5 Greenhouse / Lever postings from the match shortlist. Hosts allowed:
job-boards(.eu).greenhouse.io, boards.greenhouse.io, jobs.lever.co. robots.txt checked 2026-12-13/14:
Greenhouse job-boards has no rules; Lever allows all with `Crawl-delay: 1` (we wait 3 s). **Ashby excluded:** its
form loads via `/api/`, which `jobs.ashbyhq.com/robots.txt` disallows. robots.txt is not a grant of permission;
this run is the owner's own browsing of public pages, one at a time, with no data entered or sent.

### Run 1 — 2026-12-14 00:38 IST, owner's Mac, `--headed --country IN`, 4 postings

| Posting | Result | Writes blocked |
|---|---|---|
| GitLab, Intermediate Backend Engineer, Authorization (Bangalore) | Landed on the board listing (search + department only): job closed. Was reported as SUPPORTED. | 0 |
| GitLab, Intermediate Backend Engineer, India (Bangalore) | Same: job closed. | 0 |
| GitLab, Backend Engineer (Python), AI Engineering (remote CA/PL/UK) | Form read: 19 questions, 8 required. | 0 |
| CRED, fraud analytics engineer (Lever) | hCaptcha present → HUMAN_ACTION_REQUIRED; 11 questions read. | **11** |

Nothing was typed, uploaded or sent. The Lever page attempted 11 write requests (none got through).

**Defects found and fixed (each now has a fake-portal test, and each fix was mutation-checked):**
1. Closed jobs reported as SUPPORTED → no submit/next control is now `NO_FORM`; a redirect away from the
   posting path gives `job_closed_or_moved`.
2. **Wrong answer source:** "Are you subject to any employment agreements … with your current employer?"
   (a yes/no dropdown) was mapped to the profile's *employer name*. Profile answers now apply only to short
   captions (≤ 60 chars) and never to yes/no questions on option fields.
3. Greenhouse resume upload labelled "Attach" (its button) → not recognised as the resume and not marked
   required. The field caption next to the upload is now used, plus the field id (`resume`).
4. Lever labels carried widget text ("ATTACH RESUME/CV… Analyzing resume…", "No location found…") and the
   `✱` marker was not read as required → visible text only (`innerText`), `✱` = required, text after it dropped.
5. Yes/no questions rendered as comboboxes (Greenhouse) were never answerable for work authorization → allowed
   when the question is yes/no; the fill still fails safely if no matching option appears.
6. "What is your current country of residence?" → answered from the profile country.

Still owner-answered by design: previous employment at the company, current location in specific countries,
employment agreements, interview-accessibility needs, free-text questions. These suit the approved-answer bank
(M06 dashboard). Note: `--country` is the *job's* country; for remote roles outside India leave it unset so
work-authorization questions go to the owner.

### Run 2 — 2026-12-14 02:24 IST, GitLab Backend Engineer (Python), answer bank loaded, countries read from listing

Job location "Remote, Canada; Remote, Poland; Remote, United Kingdom" → CA, GB, PL. **8 of 8 required questions
answered automatically** (sponsorship = Yes per owner rule; agreements, previous employment, current location from
the answer bank). New: Greenhouse now shows a reCAPTCHA on this form (not detected on run 1) → the system fills
but the owner clicks Submit (no CAPTCHA automation). Fixed: upload widgets labelled "Enter manually" (now use the
field caption) and phone-country pickers whose options read "India +91" (prefix match when exactly one option fits).
