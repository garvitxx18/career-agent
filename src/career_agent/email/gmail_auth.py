"""Gmail read-only authorization for the dedicated job-search mailbox (ADR-0003, charter §7).

* Scope: gmail.readonly only. No send, no modify.
* Installed-app (Desktop) OAuth flow, run by the owner on the Mac; the browser handles sign-in.
* The resulting authorized-user JSON (incl. refresh token) goes to the SecretStore (Keychain),
  never to disk in the repo, logs or chat.
* External apps in Testing: authorizations and refresh tokens expire seven days after consent.
  We record consent time and surface a reauthorization reminder; an invalid_grant raises
  ReauthRequired instead of retrying.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from career_agent.auth.secrets import SecretRef, SecretStore

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
TESTING_LIFETIME = timedelta(days=7)
REMIND_BEFORE = timedelta(days=1)


class ReauthRequired(Exception):
    """Gmail authorization expired or was revoked; the owner must run the auth command again."""


@dataclass(frozen=True)
class GmailAuthStatus:
    mailbox: str
    authorized: bool
    consented_at: datetime | None
    expires_at: datetime | None  # Testing-mode expiry (conservative: assume Testing)

    def needs_reauth_soon(self, now: datetime) -> bool:
        return self.expires_at is None or now >= self.expires_at - REMIND_BEFORE


def token_ref(mailbox: str) -> SecretRef:
    return SecretRef(f"gmail:authorized_user:{mailbox.lower()}")


def meta_ref(mailbox: str) -> SecretRef:
    return SecretRef(f"gmail:consent_meta:{mailbox.lower()}")


def authorize_interactive(
    client_secret_file: Path,
    mailbox: str,
    store: SecretStore,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> GmailAuthStatus:
    """Owner-run: opens the browser for Google sign-in and stores the authorization in the SecretStore."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_secrets_file(str(client_secret_file), scopes=SCOPES)
    creds = flow.run_local_server(
        port=0,
        access_type="offline",
        prompt="consent",  # always issue a fresh refresh token
        login_hint=mailbox,
        authorization_prompt_message="Opening Google sign-in for {url}",
        success_message="Career Agent: Gmail read-only access granted. You can close this tab.",
        open_browser=True,
        timeout_seconds=300,
    )
    granted = set(creds.granted_scopes or SCOPES)
    if not set(SCOPES) <= granted:
        raise ReauthRequired("gmail.readonly was not granted on the consent screen")
    store.put(token_ref(mailbox), creds.to_json())
    consented = now()
    store.put(meta_ref(mailbox), json.dumps({"consented_at": consented.isoformat()}))
    return status(mailbox, store)


def status(mailbox: str, store: SecretStore) -> GmailAuthStatus:
    raw_meta = store.get(meta_ref(mailbox))
    consented = datetime.fromisoformat(json.loads(raw_meta)["consented_at"]) if raw_meta else None
    authorized = store.get(token_ref(mailbox)) is not None
    return GmailAuthStatus(
        mailbox=mailbox,
        authorized=authorized,
        consented_at=consented,
        expires_at=consented + TESTING_LIFETIME if consented else None,
    )


def load_credentials(mailbox: str, store: SecretStore) -> Any:
    """Credentials object for API calls. Raises ReauthRequired if missing or expired/revoked."""
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    raw = store.get(token_ref(mailbox))
    if raw is None:
        raise ReauthRequired(f"no Gmail authorization stored for {mailbox}")
    creds = Credentials.from_authorized_user_info(json.loads(raw), scopes=SCOPES)  # type: ignore[no-untyped-call]
    if not creds.valid:
        try:
            creds.refresh(Request())
        except RefreshError as e:
            # invalid_grant: Testing 7-day expiry, password change or revocation. Never loop.
            raise ReauthRequired("Gmail authorization expired or revoked; re-run the auth command") from e
        store.put(token_ref(mailbox), creds.to_json())
    return creds
