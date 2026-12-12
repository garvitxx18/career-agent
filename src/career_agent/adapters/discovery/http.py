"""The only network egress path for discovery (THREAT_MODEL T3, T9).

Guarantees:
  * https only, port 443, no userinfo, host must be on an explicit allowlist of
    documented public listing-API hosts;
  * every resolved IP must be globally routable (blocks private, loopback,
    link-local, metadata 169.254.169.254, CGNAT, reserved);
  * redirects are never followed (a redirect means the portal changed);
  * bounded timeout, bounded response size, per-host minimum interval;
  * errors map to the adapter taxonomy, so callers never guess "closed" from an error.
"""

from __future__ import annotations

import ipaddress
import json
import socket
import threading
import time
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import urlsplit

import httpx

from career_agent.domain.enums import AdapterStatus

USER_AGENT = "career-agent/0.1 (single-user personal job search; read-only public listings)"

# Documented, unauthenticated listing-API hosts (docs/research/M00_PORTAL_FEASIBILITY.md).
LISTING_API_HOSTS: frozenset[str] = frozenset(
    {
        "boards-api.greenhouse.io",
        "api.lever.co",
        "api.eu.lever.co",
        "api.ashbyhq.com",
    }
)

Resolver = Callable[[str], Iterable[str]]


class FetchError(Exception):
    def __init__(self, status: AdapterStatus, message: str) -> None:
        super().__init__(f"{status}: {message}")
        self.status = status


class UrlRejected(FetchError):
    def __init__(self, message: str) -> None:
        super().__init__(AdapterStatus.POLICY_BLOCKED, message)


def default_resolver(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return sorted({str(info[4][0]) for info in infos})


def check_url(url: str, allowed_hosts: frozenset[str], resolver: Resolver = default_resolver) -> str:
    """Validate a URL for egress. Returns the lower-cased host."""
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise UrlRejected("only https is allowed")
    if parts.username or parts.password:
        raise UrlRejected("credentials in URL are not allowed")
    if parts.port not in (None, 443):
        raise UrlRejected("non-standard port")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host or host not in allowed_hosts:
        raise UrlRejected(f"host not allowlisted: {host or '<empty>'}")
    try:
        addresses = list(resolver(host))
    except OSError as e:
        raise FetchError(AdapterStatus.RETRYABLE_READ_ERROR, f"dns failure for {host}") from e
    if not addresses:
        raise FetchError(AdapterStatus.RETRYABLE_READ_ERROR, f"no addresses for {host}")
    for addr in addresses:
        ip = ipaddress.ip_address(addr.split("%")[0])
        if not ip.is_global:
            raise UrlRejected(f"{host} resolves to non-public address {ip}")
    return host


class SafeFetcher:
    def __init__(
        self,
        allowed_hosts: frozenset[str] = LISTING_API_HOSTS,
        *,
        transport: httpx.BaseTransport | None = None,
        resolver: Resolver = default_resolver,
        timeout_s: float = 20.0,
        max_bytes: int = 32 * 1024 * 1024,  # large boards (e.g. Databricks with content) exceed 8 MiB
        min_interval_s: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._allowed = allowed_hosts
        self._resolver = resolver
        self._max_bytes = max_bytes
        self._min_interval = min_interval_s
        self._sleep = sleep
        self._monotonic = monotonic
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()
        self._client = httpx.Client(
            transport=transport,
            timeout=httpx.Timeout(timeout_s),
            follow_redirects=False,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )

    def close(self) -> None:
        self._client.close()

    def _throttle(self, host: str) -> None:
        with self._lock:
            now = self._monotonic()
            wait = self._last.get(host, -1e9) + self._min_interval - now
            if wait > 0:
                self._sleep(wait)
                now = self._monotonic()
            self._last[host] = now

    def get_json(self, url: str, params: dict[str, str] | None = None) -> Any:
        host = check_url(url, self._allowed, self._resolver)
        self._throttle(host)
        try:
            with self._client.stream("GET", url, params=params) as resp:
                status = resp.status_code
                if 300 <= status < 400:
                    raise FetchError(AdapterStatus.PORTAL_CHANGED, f"unexpected redirect {status} from {host}")
                if status == 404:
                    raise FetchError(AdapterStatus.UNSUPPORTED, f"not found at {host} (board token or posting id)")
                if status == 429 or status >= 500:
                    raise FetchError(AdapterStatus.RETRYABLE_READ_ERROR, f"http {status} from {host}")
                if status >= 400:
                    raise FetchError(AdapterStatus.UNSUPPORTED, f"http {status} from {host}")
                body = bytearray()
                for chunk in resp.iter_bytes():
                    body.extend(chunk)
                    if len(body) > self._max_bytes:
                        raise FetchError(AdapterStatus.RETRYABLE_READ_ERROR, "response exceeds size limit")
        except httpx.TimeoutException as e:
            raise FetchError(AdapterStatus.RETRYABLE_READ_ERROR, f"timeout from {host}") from e
        except httpx.TransportError as e:
            raise FetchError(AdapterStatus.RETRYABLE_READ_ERROR, f"transport error from {host}") from e
        try:
            return json.loads(bytes(body))
        except ValueError as e:
            raise FetchError(AdapterStatus.PORTAL_CHANGED, f"non-JSON response from {host}") from e
