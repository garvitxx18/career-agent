"""Redaction of secrets and PII before anything reaches logs or a model payload.

Conservative by design: false positives (over-redaction) are acceptable,
false negatives are not. Charter §1, §12; THREAT_MODEL T2/T7.
"""

from __future__ import annotations

import logging
import re

REDACTED = "[REDACTED]"

_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("google_access_token", re.compile(r"ya29\.[0-9A-Za-z_\-]{20,}")),
    ("google_refresh_token", re.compile(r"1//[0-9A-Za-z_\-]{20,}")),
    ("jwt", re.compile(r"eyJ[0-9A-Za-z_\-]{8,}\.[0-9A-Za-z_\-]{8,}\.[0-9A-Za-z_\-]{8,}")),
    ("bearer", re.compile(r"(?i)\bbearer\s+[0-9A-Za-z._\-~+/]{12,}=*")),
    (
        "private_key",
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    ),
    (
        "kv_secret",
        re.compile(
            r"(?i)\b(password|passwd|pwd|secret|api[_-]?key|token|otp|passcode|cookie|set-cookie|session[_-]?id)"
            r"(\s*[:=]\s*|\s+is\s+)"
            r"(\"[^\"]*\"|'[^']*'|[^\s,;]+)"
        ),
    ),
    (
        "otp_phrase",
        re.compile(
            r"(?i)\b(code|otp|one[- ]time (?:pass(?:word|code)?|code)|verification code)\b[^0-9\n]{0,40}\b\d{4,8}\b"
        ),
    ),
    ("email", re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")),
    (
        "phone",
        re.compile(r"(?<![\w])(?:\+?\d{1,3}[\s\-]?)?(?:\(?\d{2,5}\)?[\s\-]?)?\d{3,5}[\s\-]?\d{4,5}(?![\w])"),
    ),
    ("url_secret_param", re.compile(r"(?i)([?&](?:token|code|key|sig|signature|auth|session)=)[^&\s#]+")),
]


def redact(text: str) -> str:
    out = text
    for name, pattern in _PATTERNS:
        if name == "kv_secret":
            out = pattern.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", out)
        elif name == "url_secret_param":
            out = pattern.sub(lambda m: f"{m.group(1)}{REDACTED}", out)
        else:
            out = pattern.sub(REDACTED, out)
    return out


class RedactingFilter(logging.Filter):
    """Attach to every handler. Redacts the fully formatted message and args."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # malformed format args: keep going, never crash logging
            message = str(record.msg)
        record.msg = redact(message)
        record.args = None
        return True


def install_redaction(logger: logging.Logger | None = None) -> None:
    target = logger or logging.getLogger()
    flt = RedactingFilter()
    target.addFilter(flt)
    for handler in target.handlers:
        handler.addFilter(flt)
