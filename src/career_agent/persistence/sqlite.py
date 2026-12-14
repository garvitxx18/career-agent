"""Local durable DocumentStore on SQLite (one file on the owner's Mac, outside the repo).

Same optimistic-transaction semantics as InMemoryStore and Firestore: reads record a version, the commit
re-checks those versions inside `BEGIN IMMEDIATE` (one writer at a time) and the whole function is retried
on conflict. Documents are JSON. No cloud resources involved.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from career_agent.persistence.base import AlreadyExists, Doc, ReadAfterWrite, TransactionContention

T = TypeVar("T")
_Key = tuple[str, str]
_DELETE = object()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS docs (
  collection TEXT NOT NULL,
  doc_id     TEXT NOT NULL,
  version    INTEGER NOT NULL,
  data       TEXT NOT NULL,
  PRIMARY KEY (collection, doc_id)
);
"""


class _Conflict(Exception):
    pass


class _SqliteTx:
    def __init__(self, store: SqliteStore) -> None:
        self._store = store
        self._reads: dict[_Key, int] = {}
        self._writes: dict[_Key, Any] = {}
        self._creates: set[_Key] = set()

    def get(self, collection: str, doc_id: str) -> Doc | None:
        if self._writes:
            raise ReadAfterWrite("all reads must precede writes in a transaction")
        version, data = self._store._read(collection, doc_id)
        self._reads[(collection, doc_id)] = version
        return data

    def create(self, collection: str, doc_id: str, data: Doc) -> None:
        self._creates.add((collection, doc_id))
        self._writes[(collection, doc_id)] = json.dumps(data, default=str)

    def set(self, collection: str, doc_id: str, data: Doc) -> None:
        self._writes[(collection, doc_id)] = json.dumps(data, default=str)

    def delete(self, collection: str, doc_id: str) -> None:
        self._writes[(collection, doc_id)] = _DELETE


class SqliteStore:
    def __init__(self, path: Path | str, max_attempts: int = 10) -> None:
        self._path = str(path)
        if self._path != ":memory:":
            Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._max_attempts = max_attempts
        self._memory_conn: sqlite3.Connection | None = None
        with self._conn() as c:
            c.executescript(_SCHEMA)
        if self._path != ":memory:":
            Path(self._path).chmod(0o600)  # holds personal data: owner-only

    def _conn(self) -> sqlite3.Connection:
        if self._path == ":memory:":  # one shared connection so tests see one database
            if self._memory_conn is None:
                self._memory_conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
            return self._memory_conn
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self._path, timeout=30, isolation_level=None)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")  # safe with WAL; avoids a disk flush per small write
            self._local.conn = conn
        return conn

    def _read(self, collection: str, doc_id: str) -> tuple[int, Doc | None]:
        row = (
            self._conn()
            .execute("SELECT version, data FROM docs WHERE collection=? AND doc_id=?", (collection, doc_id))
            .fetchone()
        )
        return (0, None) if row is None else (int(row[0]), json.loads(row[1]))

    def _commit(self, tx: _SqliteTx) -> None:
        conn = self._conn()
        lock = _MEMORY_LOCK if self._path == ":memory:" else _NullLock()
        with lock:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for (col, did), seen in tx._reads.items():
                    row = conn.execute(
                        "SELECT version FROM docs WHERE collection=? AND doc_id=?", (col, did)
                    ).fetchone()
                    if (int(row[0]) if row else 0) != seen:
                        raise _Conflict
                for col, did in tx._creates:
                    if conn.execute("SELECT 1 FROM docs WHERE collection=? AND doc_id=?", (col, did)).fetchone():
                        raise AlreadyExists(f"{col}/{did}")
                for (col, did), value in tx._writes.items():
                    if value is _DELETE:
                        conn.execute("DELETE FROM docs WHERE collection=? AND doc_id=?", (col, did))
                    else:
                        conn.execute(
                            "INSERT INTO docs(collection, doc_id, version, data) VALUES(?,?,1,?) "
                            "ON CONFLICT(collection, doc_id) DO UPDATE SET version=version+1, data=excluded.data",
                            (col, did, value),
                        )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def run_transaction(self, fn: Callable[[_SqliteTx], T]) -> T:
        for _ in range(self._max_attempts):
            tx = _SqliteTx(self)
            result = fn(tx)
            try:
                self._commit(tx)
            except _Conflict:
                continue
            return result
        raise TransactionContention("transaction aborted after retries")

    def get(self, collection: str, doc_id: str) -> Doc | None:
        return self._read(collection, doc_id)[1]

    def list_where(self, collection: str, field: str, value: Any, limit: int = 100) -> list[Doc]:
        rows = (
            self._conn()
            .execute(
                "SELECT data FROM docs WHERE collection=? AND json_extract(data, ?) IS ? ORDER BY doc_id LIMIT ?",
                (collection, f"$.{field}", value, limit),
            )
            .fetchall()
        )
        return [json.loads(r[0]) for r in rows]

    def list_all(self, collection: str, limit: int = 10_000) -> list[Doc]:
        rows = (
            self._conn()
            .execute("SELECT data FROM docs WHERE collection=? ORDER BY doc_id LIMIT ?", (collection, limit))
            .fetchall()
        )
        return [json.loads(r[0]) for r in rows]


class _NullLock:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *_: object) -> None:
        return None


_MEMORY_LOCK = threading.Lock()
