"""Email verification broker (charter §7).

Binds each pending verification to portal, mailbox, expected sender domains and a time window.
Codes/links found in matching mail are held in memory only and handed straight to the portal
driver by the AuthBroker. They are never returned to callers outside auth/, logged, persisted
or shown to a model.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from urllib.parse import urlsplit

from career_agent.email.gmail_reader import EmailMessage

_CODE = re.compile(r"(?:code|otp|passcode|pin)[^0-9\n]{0,40}\b(\d{4,8})\b", re.I)
_LINK = re.compile(r"https://[^\s<>\"')]+", re.I)
CLOCK_SKEW = timedelta(seconds=60)


class VerificationStatus(StrEnum):
    PENDING = "PENDING"
    READY = "READY"
    AMBIGUOUS = "AMBIGUOUS"  # two different codes/links after issue -> human
    EXPIRED = "EXPIRED"
    REJECTED = "REJECTED"  # link pointed outside the portal's allowlist (phishing guard)


@dataclass
class Challenge:
    challenge_id: str
    portal_id: str
    mailbox: str
    expected_sender_domains: tuple[str, ...]
    allowed_link_hosts: tuple[str, ...]
    issued_at: datetime
    window: timedelta
    kind: str  # "code" | "link"
    status: VerificationStatus = VerificationStatus.PENDING
    _value: str | None = field(default=None, repr=False)  # never in repr/logs
    _source_message: str | None = None


class VerificationBroker:
    def __init__(self) -> None:
        self._pending: dict[str, Challenge] = {}

    def open(
        self,
        portal_id: str,
        mailbox: str,
        expected_sender_domains: tuple[str, ...],
        allowed_link_hosts: tuple[str, ...],
        issued_at: datetime,
        kind: str = "code",
        window: timedelta = timedelta(minutes=15),
    ) -> Challenge:
        ch = Challenge(
            "vch_" + uuid.uuid4().hex,
            portal_id,
            mailbox.lower(),
            tuple(d.lower() for d in expected_sender_domains),
            tuple(h.lower() for h in allowed_link_hosts),
            issued_at,
            window,
            kind,
        )
        self._pending[ch.challenge_id] = ch
        return ch

    def offer(self, msg: EmailMessage) -> None:
        """Called by the mailbox ingestor for each VERIFICATION email."""
        for ch in self._pending.values():
            if ch.status not in (VerificationStatus.PENDING, VerificationStatus.READY):
                continue
            if not any(msg.from_domain == d or msg.from_domain.endswith("." + d) for d in ch.expected_sender_domains):
                continue
            if msg.received_at < ch.issued_at - CLOCK_SKEW:
                continue  # stale: sent before this challenge was issued
            if msg.received_at > ch.issued_at + ch.window:
                continue
            value = self._extract(ch, msg)
            if value is None:
                continue
            if ch.status is VerificationStatus.READY and value != ch._value and msg.message_id != ch._source_message:
                ch.status, ch._value = VerificationStatus.AMBIGUOUS, None
                continue
            ch.status, ch._value, ch._source_message = VerificationStatus.READY, value, msg.message_id

    def _extract(self, ch: Challenge, msg: EmailMessage) -> str | None:
        text = f"{msg.subject}\n{msg.text}"
        if ch.kind == "code":
            m = _CODE.search(text)
            return str(m.group(1)) if m else None
        for url in _LINK.findall(text):
            host = (urlsplit(url).hostname or "").lower()
            if any(host == h or host.endswith("." + h) for h in ch.allowed_link_hosts):
                return str(url)
        if _LINK.search(text):
            ch.status = VerificationStatus.REJECTED  # verification link to an unexpected host
        return None

    def status(self, challenge_id: str, now: datetime) -> VerificationStatus:
        ch = self._pending[challenge_id]
        if ch.status is VerificationStatus.PENDING and now > ch.issued_at + ch.window:
            ch.status = VerificationStatus.EXPIRED
        return ch.status

    def consume(self, challenge_id: str) -> str:
        """One-time read, for AuthBroker only. Clears the value and closes the challenge."""
        ch = self._pending.pop(challenge_id)
        if ch.status is not VerificationStatus.READY or ch._value is None:
            raise ValueError(f"challenge not ready: {ch.status}")
        value, ch._value = ch._value, None
        return value
