"""Owner-run Gmail commands for the dedicated job-search mailbox (read-only access).

  uv run python scripts/gmail_auth.py authorize --mailbox you.jobs@gmail.com
  uv run python scripts/gmail_auth.py status    --mailbox you.jobs@gmail.com
  uv run python scripts/gmail_auth.py poll      --mailbox you.jobs@gmail.com [--days 30]

The authorization is stored in the macOS Keychain (service "career-agent"); nothing is written to the repo.
`poll` prints only sender domain, kind and a redacted subject. It never prints message bodies,
codes or links, and it never sends, labels or deletes mail (the scope cannot).
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from career_agent.auth.secrets import KeyringSecretStore
from career_agent.config import Settings
from career_agent.domain.registry import load_registry
from career_agent.email import ingest
from career_agent.email.gmail_auth import ReauthRequired, authorize_interactive, load_credentials, status
from career_agent.email.gmail_reader import RestGmailApi
from career_agent.persistence.memory import InMemoryStore

ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "config" / "private" / "gmail_oauth_client.json"
IST = ZoneInfo("Asia/Kolkata")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["authorize", "status", "poll"])
    ap.add_argument("--mailbox", required=True)
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--client", type=Path, default=CLIENT)
    args = ap.parse_args()
    store = KeyringSecretStore()

    if args.command == "authorize":
        if not args.client.exists():
            print(f"OAuth client file not found: {args.client}", file=sys.stderr)
            return 2
        st = authorize_interactive(args.client, args.mailbox, store)
        print(
            f"Authorized {st.mailbox} (gmail.readonly). Re-run 'authorize' before "
            f"{st.expires_at.astimezone(IST):%a %d %b %H:%M IST} (Testing-mode apps expire after 7 days)."
        )
        return 0

    st = status(args.mailbox, store)
    if args.command == "status":
        if not st.authorized:
            print("Not authorized. Run the 'authorize' command.")
            return 1
        assert st.expires_at is not None
        flag = "  <- reauthorize soon" if st.needs_reauth_soon(datetime.now(UTC)) else ""
        print(f"{st.mailbox}: authorized; assumed expiry {st.expires_at.astimezone(IST):%a %d %b %H:%M IST}{flag}")
        return 0

    try:
        creds = load_credentials(args.mailbox, store)
    except ReauthRequired as exc:
        print(f"Reauthorization needed: {exc}", file=sys.stderr)
        return 1
    ingest.INITIAL_QUERY = f"newer_than:{args.days}d -in:chats"
    companies = load_registry(ROOT / Settings().registry_path)
    mem = InMemoryStore()  # dry run: nothing persisted beyond this process
    ing = ingest.MailboxIngestor(RestGmailApi(creds), mem, args.mailbox, companies, lambda: [])
    report = ing.poll()
    print(f"fetched={report.fetched} events={report.new_events} verification={report.verification}")
    for ev in sorted(
        mem.list_where(ingest.EVENTS, "source", "rules", 500) + mem.list_where(ingest.EVENTS, "source", "none", 500),
        key=lambda e: e["received_at"],
    ):
        print(
            f"{ev['received_at'][:16]}  {ev['kind']:<21} {ev['from_domain']:<28} "
            f"{ev['company_id'] or '-':<12} {ev['subject_redacted'][:70]}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
