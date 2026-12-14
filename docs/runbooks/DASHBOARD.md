# Runbook: dashboard and assisted apply

```bash
cd ~/career-agent && git pull && uv sync && uv run playwright install chromium
uv run python scripts/refresh.py              # find + score jobs (≤15 new Gemini calls; cached ones free)
uv run python scripts/dashboard.py            # opens http://127.0.0.1:8765
```

1. Top bar: **Switch to Assisted** (needed once). **Stop everything** pauses all applying immediately.
2. Jobs → **Apply**: your resume is attached unchanged (put your own PDF at `config/private/resume.pdf`, else your
   profile is rendered in its original order; `--tailor-resume` lets Gemini tailor it). A browser window opens on
   the job's application page. Questions with no saved answer get a Gemini draft from your profile facts (blue
   outline: read it); `--no-gemini-answers` turns that off.
3. In the window: sign in or create the account yourself if the site asks (Workday does; the sign-in is saved for
   that site next time). The agent fills what it knows as each page appears; green outlines = filled by it,
   orange = yours, red = sensitive/consent. Cookie banners get "Reject all / necessary only" automatically (never
   Accept); if a banner or pop-up offers no such choice, close it and the filling continues. Do the CAPTCHA, answer the orange ones, check everything, click Submit.
4. When the confirmation page appears it is recorded automatically. If you close the window without it, the
   dashboard asks "Did you submit it?" before it lets you open that application again.
5. **Add a job**: paste a Greenhouse/Lever/Ashby link, or a page on a registry company's own site (e.g. Workday).

Data lives outside the repo: `~/.career-agent/state.db` (jobs, applications), `~/.career-agent/artifacts/`
(resume PDFs), `~/.career-agent/browser-profiles/` (saved sign-ins). All readable only by you.
