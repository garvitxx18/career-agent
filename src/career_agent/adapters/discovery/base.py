"""Normalized adapter output and helpers shared by all listing adapters."""

from __future__ import annotations

import html
import re
from datetime import UTC, datetime
from enum import StrEnum
from html.parser import HTMLParser
from typing import Protocol
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict

from career_agent.domain.models import Company

MAX_DESCRIPTION_CHARS = 60_000
_PLACEHOLDER_REQ = re.compile(r"^(n/?a|na|none|null|tbd|tba|-+|0+|\?+|req|x+)$", re.I)


class Workplace(StrEnum):
    REMOTE = "REMOTE"
    HYBRID = "HYBRID"
    ONSITE = "ONSITE"
    UNKNOWN = "UNKNOWN"


class Posting(BaseModel):
    """One posting as an ATS feed reports it, normalized. Untrusted content."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ats: str  # greenhouse | lever | ashby | manual
    tenant: str  # board token / site / org, or "manual"
    posting_id: str  # the ATS's own id for this posting
    group_key: str  # stable key for "same job": requisition id or ATS job-group id
    requisition_id: str | None  # employer requisition id, when the feed provides a real one
    title: str
    locations: list[str]
    workplace: Workplace
    employment_type: str | None = None
    department: str | None = None
    official_url: str | None  # only set when the host is verified for this company
    apply_url: str | None = None
    description_text: str
    posted_at: datetime | None = None
    updated_at: datetime | None = None
    source_url: str  # the API URL this came from (provenance)


class DiscoveryAdapter(Protocol):
    ats: str

    def list_postings(self, company: Company) -> list[Posting]: ...
    def get_posting(self, company: Company, posting_id: str) -> Posting: ...


# ---------- helpers ----------


class _TextExtractor(HTMLParser):
    _BLOCK = frozenset({"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section"})
    _SKIP = frozenset({"script", "style"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP:
            self._skip += 1
        elif tag in self._BLOCK:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP and self._skip:
            self._skip -= 1
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_to_text(markup: str | None, *, escaped: bool = False) -> str:
    """HTML -> plain text. Scripts/styles dropped; never executed or rendered."""
    if not markup:
        return ""
    if escaped:  # Greenhouse returns entity-escaped HTML in `content`
        markup = html.unescape(markup)
    parser = _TextExtractor()
    parser.feed(markup)
    parser.close()
    text = "".join(parts for parts in parser.parts)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:MAX_DESCRIPTION_CHARS]


def clean_requisition(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or _PLACEHOLDER_REQ.match(text):
        return None
    return text[:200]


def parse_ts(value: object) -> datetime | None:
    """ISO-8601 string or epoch milliseconds -> aware UTC datetime."""
    if value is None or value == "":
        return None
    if isinstance(value, int | float):
        return datetime.fromtimestamp(value / 1000, tz=UTC)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


def verified_url(url: object, company: Company, ats_hosts: frozenset[str]) -> str | None:
    """Keep a posting URL only if it is https and on the company's or ATS's known hosts."""
    if not isinstance(url, str):
        return None
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    allowed = {h.lower() for h in company.allowed_destinations} | ats_hosts
    if parts.scheme == "https" and host in allowed and not parts.username:
        return url
    return None


def workplace_from_text(*values: str | None) -> Workplace:
    blob = " ".join(v for v in values if v).lower()
    if "hybrid" in blob:
        return Workplace.HYBRID
    if "remote" in blob:
        return Workplace.REMOTE
    if any(w in blob for w in ("on-site", "onsite", "in-office", "in office")):
        return Workplace.ONSITE
    return Workplace.UNKNOWN
