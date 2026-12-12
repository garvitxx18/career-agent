"""Firestore (Native mode) DocumentStore (ADR-0002).

Integration-tested against the Firestore emulator (tests/integration, marker
`firestore`), which runs in CI and on the owner's machine. Never point tests at a
real project: the constructor refuses to run tests without FIRESTORE_EMULATOR_HOST.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from typing import Any, TypeVar

from google.api_core import exceptions as gexc
from google.cloud import firestore

from career_agent.persistence.base import AlreadyExists, Doc, ReadAfterWrite, TransactionContention

T = TypeVar("T")


class _FirestoreTx:
    def __init__(self, client: firestore.Client, tx: firestore.Transaction) -> None:
        self._client = client
        self._tx = tx
        self._wrote = False

    def _ref(self, collection: str, doc_id: str) -> Any:
        return self._client.collection(collection).document(doc_id)

    def get(self, collection: str, doc_id: str) -> Doc | None:
        if self._wrote:
            raise ReadAfterWrite("all reads must precede writes in a transaction")
        snap = self._ref(collection, doc_id).get(transaction=self._tx)
        return snap.to_dict() if snap.exists else None

    def create(self, collection: str, doc_id: str, data: Doc) -> None:
        self._wrote = True
        self._tx.create(self._ref(collection, doc_id), data)

    def set(self, collection: str, doc_id: str, data: Doc) -> None:
        self._wrote = True
        self._tx.set(self._ref(collection, doc_id), data)

    def delete(self, collection: str, doc_id: str) -> None:
        self._wrote = True
        self._tx.delete(self._ref(collection, doc_id))


class FirestoreStore:
    """Firestore store with bounded, jittered retries on contention.

    The client library retries an aborted transaction immediately (no backoff) and,
    when it gives up, raises a bare ValueError. Both are handled here so callers only
    ever see AlreadyExists or TransactionContention.
    """

    def __init__(
        self,
        client: firestore.Client,
        max_attempts: int = 5,
        outer_attempts: int = 4,
        base_backoff_s: float = 0.05,
    ) -> None:
        self._client = client
        self._max_attempts = max_attempts
        self._outer_attempts = outer_attempts
        self._base_backoff_s = base_backoff_s

    def run_transaction(self, fn: Callable[[_FirestoreTx], T]) -> T:
        @firestore.transactional
        def _run(tx: firestore.Transaction) -> T:
            return fn(_FirestoreTx(self._client, tx))

        last: Exception | None = None
        for attempt in range(self._outer_attempts):
            try:
                return _run(self._client.transaction(max_attempts=self._max_attempts))  # type: ignore[no-any-return]
            except gexc.AlreadyExists as e:
                raise AlreadyExists(str(e)) from e
            except gexc.Conflict as e:
                if "already exists" in str(e).lower():
                    raise AlreadyExists(str(e)) from e
                last = e
            except gexc.Aborted as e:
                last = e
            except ValueError as e:
                # google-cloud-firestore: "Failed to commit transaction in N attempts."
                if "failed to commit transaction" not in str(e).lower():
                    raise
                last = e
            # jittered exponential backoff before the next outer attempt
            delay = self._base_backoff_s * (2**attempt)
            time.sleep(delay + random.uniform(0, delay))  # noqa: S311 - jitter, not crypto
        raise TransactionContention(f"transaction aborted after retries: {last}") from last

    def get(self, collection: str, doc_id: str) -> Doc | None:
        snap = self._client.collection(collection).document(doc_id).get()
        return snap.to_dict() if snap.exists else None

    def list_where(self, collection: str, field: str, value: Any, limit: int = 100) -> list[Doc]:
        query = self._client.collection(collection).where(filter=firestore.FieldFilter(field, "==", value)).limit(limit)
        return [doc for d in query.stream() if (doc := d.to_dict()) is not None]
