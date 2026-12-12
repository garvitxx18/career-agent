"""Thread-safe in-memory DocumentStore with optimistic transactions.

Used by unit tests and local runs without the emulator. Semantics mirror
Firestore closely enough that concurrency tests here are meaningful:
reads record a version; commit validates versions under a lock and retries.
"""

from __future__ import annotations

import copy
import threading
import time
from collections.abc import Callable
from typing import Any, TypeVar

from career_agent.persistence.base import AlreadyExists, Doc, ReadAfterWrite, TransactionContention

T = TypeVar("T")
_Key = tuple[str, str]
_DELETE = object()


class _Conflict(Exception):
    pass


class _MemoryTx:
    def __init__(self, store: InMemoryStore) -> None:
        self._store = store
        self._reads: dict[_Key, int] = {}
        self._writes: dict[_Key, Any] = {}
        self._creates: set[_Key] = set()

    def get(self, collection: str, doc_id: str) -> Doc | None:
        if self._writes:
            raise ReadAfterWrite("all reads must precede writes in a transaction")
        key = (collection, doc_id)
        version, data = self._store._read(key)
        self._reads[key] = version
        return copy.deepcopy(data)

    def create(self, collection: str, doc_id: str, data: Doc) -> None:
        key = (collection, doc_id)
        self._creates.add(key)
        self._writes[key] = copy.deepcopy(data)

    def set(self, collection: str, doc_id: str, data: Doc) -> None:
        self._writes[(collection, doc_id)] = copy.deepcopy(data)

    def delete(self, collection: str, doc_id: str) -> None:
        self._writes[(collection, doc_id)] = _DELETE


class InMemoryStore:
    def __init__(self, max_attempts: int = 10, commit_delay: float = 0.0) -> None:
        # commit_delay widens the read->commit window so tests can force real races.
        self._commit_delay = commit_delay
        self._lock = threading.Lock()
        self._docs: dict[_Key, Doc] = {}
        self._versions: dict[_Key, int] = {}
        self._max_attempts = max_attempts

    def _read(self, key: _Key) -> tuple[int, Doc | None]:
        with self._lock:
            return self._versions.get(key, 0), self._docs.get(key)

    def _commit(self, tx: _MemoryTx) -> None:
        with self._lock:
            for key, seen in tx._reads.items():
                if self._versions.get(key, 0) != seen:
                    raise _Conflict
            for key in tx._creates:
                if key in self._docs:
                    raise AlreadyExists(f"{key[0]}/{key[1]}")
            for key, value in tx._writes.items():
                self._versions[key] = self._versions.get(key, 0) + 1
                if value is _DELETE:
                    self._docs.pop(key, None)
                else:
                    self._docs[key] = value

    def run_transaction(self, fn: Callable[[_MemoryTx], T]) -> T:
        for _ in range(self._max_attempts):
            tx = _MemoryTx(self)
            result = fn(tx)
            if self._commit_delay:
                time.sleep(self._commit_delay)
            try:
                self._commit(tx)
            except _Conflict:
                continue
            return result
        raise TransactionContention("transaction aborted after retries")

    def get(self, collection: str, doc_id: str) -> Doc | None:
        return copy.deepcopy(self._read((collection, doc_id))[1])

    def list_where(self, collection: str, field: str, value: Any, limit: int = 100) -> list[Doc]:
        with self._lock:
            hits = [
                copy.deepcopy(d)
                for (c, _), d in sorted(self._docs.items())
                if c == collection and d.get(field) == value
            ]
        return hits[:limit]
