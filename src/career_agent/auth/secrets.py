"""Secret storage behind one interface (ADR-0003).

* KeyringSecretStore: macOS Keychain on the owner's Mac (development / local runs).
* SecretManagerStore: Google Secret Manager (M07, cloud). Not implemented yet.
* MemorySecretStore: tests only.

Secrets never go to the database, logs, model prompts, Git or chat. Callers get
values only inside the auth/email modules; everything else sees a SecretRef.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

SERVICE = "career-agent"


@dataclass(frozen=True)
class SecretRef:
    """A pointer to a secret, safe to store and log."""

    name: str  # e.g. "gmail:refresh:careers@example.com"

    def __str__(self) -> str:
        return f"secret://{SERVICE}/{self.name}"


class SecretStore(Protocol):
    def put(self, ref: SecretRef, value: str) -> None: ...
    def get(self, ref: SecretRef) -> str | None: ...
    def delete(self, ref: SecretRef) -> None: ...


class KeyringSecretStore:
    def __init__(self, service: str = SERVICE) -> None:
        import keyring

        self._kr = keyring
        self._service = service

    def put(self, ref: SecretRef, value: str) -> None:
        self._kr.set_password(self._service, ref.name, value)

    def get(self, ref: SecretRef) -> str | None:
        value: str | None = self._kr.get_password(self._service, ref.name)
        return value

    def delete(self, ref: SecretRef) -> None:
        import keyring.errors

        try:
            self._kr.delete_password(self._service, ref.name)
        except keyring.errors.PasswordDeleteError:
            pass


class MemorySecretStore:
    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    def put(self, ref: SecretRef, value: str) -> None:
        self._data[ref.name] = value

    def get(self, ref: SecretRef) -> str | None:
        return self._data.get(ref.name)

    def delete(self, ref: SecretRef) -> None:
        self._data.pop(ref.name, None)
