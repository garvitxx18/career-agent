"""Typed description of an application form as observed in the browser (no values, no PII)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class FieldKind(StrEnum):
    TEXT = "TEXT"
    EMAIL = "EMAIL"
    TEL = "TEL"
    URL = "URL"
    NUMBER = "NUMBER"
    DATE = "DATE"
    TEXTAREA = "TEXTAREA"
    SELECT = "SELECT"
    COMBOBOX = "COMBOBOX"  # ARIA combobox (e.g. react-select); options appear only when opened
    RADIO = "RADIO"  # one field per radio group
    CHECKBOX = "CHECKBOX"
    FILE = "FILE"
    PASSWORD = "PASSWORD"  # noqa: S105 (field kind, not a secret)
    UNKNOWN = "UNKNOWN"


class Blocker(StrEnum):
    CAPTCHA = "CAPTCHA"
    LOGIN_REQUIRED = "LOGIN_REQUIRED"
    NO_FORM = "NO_FORM"
    IFRAME_FORM = "IFRAME_FORM"  # form lives in a cross-origin iframe we do not drive


class FormField(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: str  # stable selector used to locate the element again (CSS, built from id/name)
    label: str
    kind: FieldKind
    required: bool
    options: list[str] = Field(default_factory=list)
    accept: str | None = None  # file inputs
    multiple: bool = False


class FormSchema(BaseModel):
    model_config = ConfigDict(frozen=True)

    url: str  # scheme://host/path, no query string
    host: str
    title: str
    fields: list[FormField]
    blockers: list[Blocker] = Field(default_factory=list)
    submit_label: str | None = None
    has_next: bool = False  # a visible Next/Continue control (multi-step form)

    def field(self, key: str) -> FormField | None:
        return next((f for f in self.fields if f.key == key), None)
