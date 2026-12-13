import json
from datetime import UTC, datetime, timedelta

import pytest

from career_agent.auth.secrets import MemorySecretStore
from career_agent.email.gmail_auth import ReauthRequired, load_credentials, meta_ref, status, token_ref


def test_status_and_reminder_window() -> None:
    store = MemorySecretStore()
    assert not status("Me@X.com", store).authorized
    t0 = datetime(2026, 12, 13, 6, tzinfo=UTC)
    store.put(token_ref("me@x.com"), "{}")
    store.put(meta_ref("me@x.com"), json.dumps({"consented_at": t0.isoformat()}))
    st = status("ME@x.com", store)  # mailbox case-insensitive
    assert st.authorized and st.expires_at == t0 + timedelta(days=7)
    assert not st.needs_reauth_soon(t0 + timedelta(days=5))
    assert st.needs_reauth_soon(t0 + timedelta(days=6, hours=1))


def test_missing_authorization_raises_reauth() -> None:
    with pytest.raises(ReauthRequired):
        load_credentials("nobody@x.com", MemorySecretStore())


def test_secret_refs_hold_no_values() -> None:
    assert "gmail" in token_ref("a@b.c").name and "@" in token_ref("a@b.c").name
