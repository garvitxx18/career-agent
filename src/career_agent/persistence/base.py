"""Storage abstraction (ADR-0002).

A minimal document-store contract that maps 1:1 onto Firestore semantics so the
in-memory implementation catches the same mistakes:
  * all reads in a transaction must happen before any write;
  * create() fails if the document exists (AlreadyExists);
  * transactions are optimistic and retried on contention.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol, TypeVar

T = TypeVar("T")
Doc = dict[str, Any]


class StoreError(Exception):
    pass


class AlreadyExists(StoreError):
    pass


class NotFound(StoreError):
    pass


class TransactionContention(StoreError):
    """Raised when a transaction could not commit after the retry budget."""


class ReadAfterWrite(StoreError):
    """Firestore forbids reads after writes inside a transaction; we enforce it everywhere."""


class Transaction(Protocol):
    def get(self, collection: str, doc_id: str) -> Doc | None: ...
    def create(self, collection: str, doc_id: str, data: Doc) -> None: ...
    def set(self, collection: str, doc_id: str, data: Doc) -> None: ...
    def delete(self, collection: str, doc_id: str) -> None: ...


class DocumentStore(Protocol):
    def run_transaction(self, fn: Callable[[Transaction], T]) -> T: ...
    def get(self, collection: str, doc_id: str) -> Doc | None: ...
    def list_where(self, collection: str, field: str, value: Any, limit: int = 100) -> list[Doc]: ...
