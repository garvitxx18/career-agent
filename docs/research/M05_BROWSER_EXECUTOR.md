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

Results: _to be filled from the owner's run._
