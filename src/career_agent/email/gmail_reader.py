"""Read-only Gmail access for the dedicated job-search mailbox (charter §7).

Polls with a durable cursor (Gmail historyId). Falls back to a bounded time query when the
history id has expired. Message bodies are untrusted content: links are never followed here.
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parseaddr
from typing import Any, Protocol

from career_agent.adapters.discovery.base import html_to_text

API = "https://gmail.googleapis.com/gmail/v1/users/me"
MAX_BODY_CHARS = 20_000


@dataclass(frozen=True)
class EmailMessage:
    message_id: str
    thread_id: str
    from_name: str
    from_addr: str
    subject: str
    received_at: datetime
    text: str  # untrusted plain text, capped

    @property
    def from_domain(self) -> str:
        return self.from_addr.rsplit("@", 1)[-1].lower() if "@" in self.from_addr else ""


class HistoryExpired(Exception):
    pass


class GmailApi(Protocol):
    def list_ids(self, query: str, max_results: int) -> list[str]: ...
    def get(self, message_id: str) -> dict[str, Any]: ...
    def history(self, start_history_id: str) -> tuple[list[str], str]: ...
    def current_history_id(self) -> str: ...


class RestGmailApi:
    """Minimal REST client on google-auth's AuthorizedSession (no discovery client needed)."""

    def __init__(self, credentials: Any, timeout_s: float = 20.0) -> None:
        from google.auth.transport.requests import AuthorizedSession

        self._s = AuthorizedSession(credentials)  # type: ignore[no-untyped-call]
        self._timeout = timeout_s

    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        r = self._s.get(f"{API}{path}", params=params, timeout=self._timeout)
        if r.status_code == 404 and path.startswith("/history"):
            raise HistoryExpired()
        r.raise_for_status()
        data: dict[str, Any] = r.json()
        return data

    def list_ids(self, query: str, max_results: int) -> list[str]:
        ids: list[str] = []
        token: str | None = None
        while len(ids) < max_results:
            params: dict[str, Any] = {"q": query, "maxResults": min(100, max_results - len(ids))}
            if token:
                params["pageToken"] = token
            data = self._get("/messages", params)
            ids += [m["id"] for m in data.get("messages", [])]
            token = data.get("nextPageToken")
            if not token:
                break
        return ids

    def get(self, message_id: str) -> dict[str, Any]:
        return self._get(f"/messages/{message_id}", {"format": "full"})

    def history(self, start_history_id: str) -> tuple[list[str], str]:
        ids: list[str] = []
        token: str | None = None
        latest = start_history_id
        while True:
            params: dict[str, Any] = {"startHistoryId": start_history_id, "historyTypes": "messageAdded"}
            if token:
                params["pageToken"] = token
            data = self._get("/history", params)
            for h in data.get("history", []):
                ids += [m["message"]["id"] for m in h.get("messagesAdded", [])]
            latest = data.get("historyId", latest)
            token = data.get("nextPageToken")
            if not token:
                return list(dict.fromkeys(ids)), latest

    def current_history_id(self) -> str:
        return str(self._get("/profile")["historyId"])


def _b64(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="replace")


def _body(payload: dict[str, Any]) -> str:
    plain, html = [], []

    def walk(part: dict[str, Any]) -> None:
        mime = part.get("mimeType", "")
        data = (part.get("body") or {}).get("data")
        if data and mime == "text/plain":
            plain.append(_b64(data))
        elif data and mime == "text/html":
            html.append(_b64(data))
        for p in part.get("parts") or []:
            walk(p)

    walk(payload)
    text = "\n".join(plain) if plain else html_to_text("\n".join(html))
    return re.sub(r"\n{3,}", "\n\n", text).strip()[:MAX_BODY_CHARS]


def parse_message(raw: dict[str, Any]) -> EmailMessage:
    payload = raw.get("payload") or {}
    headers = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}
    name, addr = parseaddr(headers.get("from", ""))
    received = datetime.fromtimestamp(int(raw.get("internalDate", "0")) / 1000, tz=UTC)
    return EmailMessage(
        message_id=raw["id"],
        thread_id=raw.get("threadId", raw["id"]),
        from_name=name,
        from_addr=addr.lower(),
        subject=headers.get("subject", "")[:300],
        received_at=received,
        text=_body(payload),
    )
