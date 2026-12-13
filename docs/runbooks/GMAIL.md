# Runbook: dedicated job-search Gmail (read-only)

Scope: `https://www.googleapis.com/auth/gmail.readonly` only. The app cannot send, delete, label or reply.
Tokens live in the macOS Keychain (service `career-agent`), never in the repo, `.env` or logs.

## One-time setup (owner, in the Google Cloud console for `career-agent-dev-gp27`)

1. Create the dedicated Gmail account and turn on 2-Step Verification.
2. `gcloud services enable gmail.googleapis.com --project=career-agent-dev-gp27`
3. Google Auth Platform → Audience: **External**, publishing status **Testing**; add the dedicated Gmail as a test user.
4. Clients → Create client → **Desktop app**, name `career-agent-desktop`. Download the JSON.
5. Save it as `~/career-agent/config/private/gmail_oauth_client.json` (git-ignored). Do not paste it anywhere.

## Authorize (every 7 days while the app is in Testing)

```bash
cd ~/career-agent
uv run python scripts/gmail_auth.py authorize --mailbox <dedicated-gmail>
uv run python scripts/gmail_auth.py status    --mailbox <dedicated-gmail>
```

A browser tab opens; sign in **with the dedicated account** (not your personal one), and accept read-only access.
Google shows an "unverified app" warning because the app is yours and unpublished. That is expected for your own
client. Testing-mode authorizations for Gmail scopes expire after 7 days; `status` warns one day before.
`poll` stops with "Reauthorization needed" once it lapses; just run `authorize` again.

## Read-only dry run

```bash
uv run python scripts/gmail_auth.py poll --mailbox <dedicated-gmail> --days 30
```

Prints one line per message: time, kind, sender domain, matched company, redacted subject. No bodies, codes or links.
Nothing is stored (in-memory only).

## Revoke

Google Account (dedicated) → Security → Third-party connections → remove "career-agent". Then delete the
Keychain items named `gmail:*` under service `career-agent` (Keychain Access app).
