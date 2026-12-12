"""Capture real public listing responses as test fixtures (owner runs this on the Mac).

Read-only: GETs to documented public listing APIs only, through the same SafeFetcher
(allowlist, SSRF guard, 1 request/second/host, no redirects). No accounts, no auth,
no application endpoints. Output contains only public employer job data.

    uv run python scripts/capture_fixtures.py            # registry boards + token probes
    uv run python scripts/capture_fixtures.py --max-jobs 15

Writes tests/fixtures/recorded/<ats>/<tenant>.json and prints a summary to paste back.
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

from career_agent.adapters.discovery.http import FetchError, SafeFetcher
from career_agent.domain.enums import DiscoveryPermission
from career_agent.domain.registry import load_registry

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tests" / "fixtures" / "recorded"

ENDPOINTS = {
    "greenhouse": ("https://boards-api.greenhouse.io/v1/boards/{t}/jobs", {"content": "true"}, "jobs"),
    "lever": ("https://api.lever.co/v0/postings/{t}", {"mode": "json"}, None),
    "ashby": ("https://api.ashbyhq.com/posting-api/job-board/{t}", {"includeCompensation": "false"}, "jobs"),
}
VENDOR = {"GREENHOUSE": "greenhouse", "LEVER": "lever", "ASHBY": "ashby"}
# Boards whose job pages were seen in M00 but whose API token is unverified.
PROBES = [("greenhouse", "razorpaysoftwareprivatelimited"), ("greenhouse", "phonepe"), ("greenhouse", "postman")]
TEXT_FIELDS = {"content", "description", "descriptionPlain", "descriptionHtml", "additional", "additionalPlain"}


def trim(item: dict[str, object], max_chars: int) -> dict[str, object]:
    out = dict(item)
    for k in TEXT_FIELDS & out.keys():
        if isinstance(out[k], str):
            out[k] = out[k][:max_chars]  # type: ignore[index]
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-jobs", type=int, default=25)
    ap.add_argument("--max-chars", type=int, default=4000)
    args = ap.parse_args()

    targets: list[tuple[str, str, str]] = []
    for c in load_registry(ROOT / "config" / "companies.registry.yaml"):
        ats = VENDOR.get(c.ats_vendor)
        if ats and c.ats_tenant and c.discovery_permission is DiscoveryPermission.DOCUMENTED_PUBLIC_API:
            targets.append((c.company_id, ats, c.ats_tenant))
    targets += [(f"probe:{t}", ats, t) for ats, t in PROBES]

    fetcher = SafeFetcher()
    summary = []
    for company_id, ats, tenant in targets:
        url, params, key = ENDPOINTS[ats]
        try:
            data = fetcher.get_json(url.format(t=tenant), params=params)
            items = data.get(key) if key and isinstance(data, dict) else data
            if not isinstance(items, list):
                raise ValueError("unexpected shape")
            kept = [trim(i, args.max_chars) for i in items[: args.max_jobs]]
            payload: object = {**data, key: kept} if key and isinstance(data, dict) else kept
            dest = OUT / ats / f"{tenant}.json"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(json.dumps(payload, indent=1, ensure_ascii=False))
            summary.append(
                {"company": company_id, "ats": ats, "tenant": tenant, "status": "OK", "jobs_total": len(items)}
            )
        except (FetchError, ValueError) as e:
            summary.append({"company": company_id, "ats": ats, "tenant": tenant, "status": "ERROR", "detail": str(e)})
    fetcher.close()
    report = {"captured_at": datetime.now(UTC).isoformat(), "results": summary}
    (OUT / "capture_summary.json").write_text(json.dumps(report, indent=1))
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
