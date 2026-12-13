# Runbook: answer bank (your standing answers for application forms)

File: `config/private/answer_bank.yaml` (git-ignored, permissions 600). Template: `config/answer_bank.template.yaml`.

```bash
uv run python scripts/answer_bank.py init    # once: copies the template
# edit config/private/answer_bank.yaml in your editor
uv run python scripts/answer_bank.py check   # validates; lists unanswered keys (never prints values)
```

How answers are chosen for a form question, in order:
1. Exact question text in the profile's `approved_answers` (one-off answers you approved).
2. Sensitive questions (gender, ethnicity, veteran, disability, DOB, nationality, criminal record, pronouns):
   only your `sensitive` values; "Decline to self-identify" picks the form's own decline wording. Otherwise you.
3. Declarations (privacy notice, certification, background check, data retention): only if you set `yes`;
   default `ASK_EACH_TIME` means you tick them yourself.
4. Profile facts (name, email, phone, links, current company/title, city, country, notice period).
5. Work authorization by the job's country. **Owner rule (2026-12-14):** sponsorship questions ("Will you now
   or in the future require sponsorship…") are answered **Yes for any job outside India** and No for India,
   following `work_authorization` (IN: yes, everything else: no). The job's countries come from its location in
   the listing (e.g. "Remote, Canada; Remote, Poland" → CA, PL). If no country can be read (bare "Remote",
   "EMEA"), or a posting mixes India with other countries, the question comes to you.
6. Fixed rules mapping common questions to your keys (start date, salary, years of X, relocation, education,
   previous employment, how you heard, accommodations...). A yes/no question only ever gets yes/no.
7. Optional (`--llm`): Gemini picks which KEY an unusual required question means. It sees the question and key
   names only, never your values, and never sensitive or declaration questions. Below 0.8 confidence → you.
Anything else goes to you. Every application is still previewed and approved by you before submission.
