"""Mailbox polling with a durable cursor and replay-safe event storage."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass

from career_agent.agents.llm import LLMGateway
from career_agent.domain.models import Company, Job
from career_agent.email.classify import EmailEvent, EmailKind, classify
from career_agent.email.gmail_reader import EmailMessage, GmailApi, HistoryExpired, parse_message
from career_agent.persistence.base import DocumentStore, Transaction

EVENTS = "email_events"
CURSORS = "email_cursors"
INITIAL_QUERY = "newer_than:30d -in:chats"
FALLBACK_QUERY = "newer_than:3d -in:chats"


@dataclass
class PollReport:
    fetched: int = 0
    new_events: int = 0
    duplicates: int = 0
    verification: int = 0
    cursor_reset: bool = False


class MailboxIngestor:
    def __init__(
        self,
        api: GmailApi,
        store: DocumentStore,
        mailbox: str,
        companies: list[Company],
        jobs: Callable[[], list[Job]],
        gateway: LLMGateway | None = None,
        verification_sink: Callable[[EmailMessage], None] | None = None,
        max_messages: int = 200,
    ) -> None:
        self._api = api
        self._store = store
        self._mailbox = mailbox.lower()
        self._companies = companies
        self._jobs = jobs
        self._gw = gateway
        self._verify_sink = verification_sink
        self._max = max_messages

    def poll(self) -> PollReport:
        report = PollReport()
        cursor = self._store.get(CURSORS, self._mailbox)
        if cursor is None:
            ids = self._api.list_ids(INITIAL_QUERY, self._max)
            new_hist = self._api.current_history_id()
        else:
            try:
                ids, new_hist = self._api.history(cursor["history_id"])
            except HistoryExpired:
                # Gmail history ids expire (~1 week). Bounded re-scan; duplicates are skipped below.
                report.cursor_reset = True
                ids = self._api.list_ids(FALLBACK_QUERY, self._max)
                new_hist = self._api.current_history_id()
        jobs = self._jobs()
        for mid in ids[: self._max]:
            if self._store.get(EVENTS, mid) is not None:
                report.duplicates += 1
                continue
            msg = parse_message(self._api.get(mid))
            report.fetched += 1
            event = classify(msg, self._companies, jobs, self._gw)
            if event.kind is EmailKind.VERIFICATION:
                report.verification += 1
                if self._verify_sink:
                    self._verify_sink(msg)  # broker handles it; nothing about it is persisted here
            if self._record(event):
                report.new_events += 1
            else:
                report.duplicates += 1
        # Cursor moves only after every message was handled (crash -> re-poll, dedupe makes it safe).
        self._store.run_transaction(lambda tx: tx.set(CURSORS, self._mailbox, {"history_id": new_hist}))
        return report

    def _record(self, event: EmailEvent) -> bool:
        doc = {
            **asdict(event),
            "kind": str(event.kind),
            "job_ids": list(event.job_ids),
            "needs_review": list(event.needs_review),
        }

        def _tx(tx: Transaction) -> bool:
            if tx.get(EVENTS, event.message_id) is not None:
                return False
            tx.create(EVENTS, event.message_id, doc)
            return True

        return self._store.run_transaction(_tx)
