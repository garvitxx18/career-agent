"""Deterministic identifiers and content hashes.

Deterministic IDs are how uniqueness is enforced on Firestore (ADR-0002): the
application document ID *is* the hash of (candidate, company, requisition), so a
second create() for the same triple fails instead of producing a duplicate.
"""

import hashlib
import re
import unicodedata

_WS = re.compile(r"\s+")


def _h(*parts: str) -> str:
    joined = "\x1f".join(parts)  # unit separator: cannot appear in normalized parts
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def normalize_text(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    return _WS.sub(" ", value).strip()


def _require(name: str, value: str) -> str:
    if not value or not value.strip():
        raise ValueError(f"{name} must be non-empty")
    if "\x1f" in value:
        raise ValueError(f"{name} contains a reserved character")
    return value.strip()


def application_id(candidate_id: str, company_id: str, requisition_id: str) -> str:
    """Unique key (candidate_id, company_id, requisition_id) -> document id."""
    return (
        "app_"
        + _h(
            _require("candidate_id", candidate_id),
            _require("company_id", company_id),
            normalize_text(_require("requisition_id", requisition_id)),
        )[:40]
    )


def canonical_job_id(company_id: str, external_requisition_id: str) -> str:
    """Canonical job key when a verified requisition id exists."""
    return (
        "job_"
        + _h(
            _require("company_id", company_id),
            normalize_text(_require("requisition_id", external_requisition_id)),
        )[:40]
    )


def provisional_job_fingerprint(company_id: str, title: str, location: str, description: str) -> str:
    """Fallback key when no verified requisition id exists; flagged for review downstream."""
    return (
        "jfp_"
        + _h(
            _require("company_id", company_id),
            normalize_text(title),
            normalize_text(location),
            normalize_text(description)[:2000],
        )[:40]
    )


def content_hash(text: str) -> str:
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()


def bytes_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
