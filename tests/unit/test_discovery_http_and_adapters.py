import json

import httpx
import pytest

from career_agent.adapters.discovery.ashby import AshbyAdapter
from career_agent.adapters.discovery.base import Workplace, clean_requisition, html_to_text, parse_ts
from career_agent.adapters.discovery.greenhouse import GreenhouseAdapter
from career_agent.adapters.discovery.http import LISTING_API_HOSTS, FetchError, UrlRejected, check_url
from career_agent.adapters.discovery.lever import PAGE, LeverAdapter
from career_agent.adapters.discovery.manual import parse_job_url
from career_agent.domain.enums import AdapterStatus
from tests.discovery_helpers import FIXTURES, company, fetcher_for, fixture_router, public_resolver

GH = "https://boards-api.greenhouse.io/v1/boards/acmegh/jobs"

# ---------------- URL guard (SSRF) ----------------


@pytest.mark.parametrize(
    "url,msg",
    [
        ("http://boards-api.greenhouse.io/v1/boards/x/jobs", "https"),
        ("https://user:pw@boards-api.greenhouse.io/x", "credentials"),
        ("https://boards-api.greenhouse.io:8443/x", "port"),
        ("https://evil.example/x", "allowlisted"),
        ("https://boards-api.greenhouse.io.evil.example/x", "allowlisted"),
        ("file:///etc/passwd", "https"),
    ],
)
def test_check_url_rejects(url, msg):
    with pytest.raises(UrlRejected, match=msg):
        check_url(url, LISTING_API_HOSTS, public_resolver)


@pytest.mark.parametrize(
    "ips", [["10.0.0.5"], ["169.254.169.254"], ["127.0.0.1"], ["::1"], ["100.64.1.1"], ["93.184.216.34", "192.168.1.1"]]
)
def test_check_url_rejects_non_public_resolution(ips):
    with pytest.raises(UrlRejected, match="non-public"):
        check_url(GH, LISTING_API_HOSTS, lambda h: ips)


def test_check_url_accepts_public():
    assert check_url(GH, LISTING_API_HOSTS, public_resolver) == "boards-api.greenhouse.io"


def test_dns_failure_is_retryable():
    def boom(host):
        raise OSError("nxdomain")

    with pytest.raises(FetchError) as e:
        check_url(GH, LISTING_API_HOSTS, boom)
    assert e.value.status is AdapterStatus.RETRYABLE_READ_ERROR


# ---------------- fetcher error taxonomy ----------------


@pytest.mark.parametrize(
    "response,status",
    [
        (httpx.Response(302, headers={"location": "https://evil.example"}), AdapterStatus.PORTAL_CHANGED),
        (httpx.Response(404), AdapterStatus.UNSUPPORTED),
        (httpx.Response(403), AdapterStatus.UNSUPPORTED),
        (httpx.Response(429), AdapterStatus.RETRYABLE_READ_ERROR),
        (httpx.Response(503), AdapterStatus.RETRYABLE_READ_ERROR),
        (httpx.Response(200, content=b"<html>not json</html>"), AdapterStatus.PORTAL_CHANGED),
    ],
)
def test_fetch_errors_map_to_taxonomy(response, status):
    f = fetcher_for(lambda r: response)
    with pytest.raises(FetchError) as e:
        f.get_json(GH)
    assert e.value.status is status


def test_timeout_is_retryable():
    def handler(r):
        raise httpx.ReadTimeout("slow", request=r)

    with pytest.raises(FetchError) as e:
        fetcher_for(handler).get_json(GH)
    assert e.value.status is AdapterStatus.RETRYABLE_READ_ERROR


def test_size_cap():
    from career_agent.adapters.discovery.http import SafeFetcher

    f = SafeFetcher(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"[" + b"1," * 5000 + b"1]")),
        resolver=public_resolver,
        max_bytes=1000,
        min_interval_s=0,
    )
    with pytest.raises(FetchError, match="size"):
        f.get_json(GH)


def test_user_agent_and_throttle():
    from career_agent.adapters.discovery.http import SafeFetcher

    seen, sleeps, clock = [], [], [100.0]
    f = SafeFetcher(
        transport=httpx.MockTransport(lambda r: seen.append(r.headers["user-agent"]) or httpx.Response(200, json={})),
        resolver=public_resolver,
        min_interval_s=1.0,
        sleep=sleeps.append,
        monotonic=lambda: clock[0],
    )
    f.get_json(GH)
    f.get_json(GH)
    assert "career-agent" in seen[0]
    assert sleeps == [1.0]


# ---------------- text helpers ----------------


def test_html_to_text_strips_scripts_and_tags():
    text = html_to_text("&lt;p&gt;Hi &amp;amp; bye&lt;/p&gt;&lt;script&gt;evil()&lt;/script&gt;", escaped=True)
    assert text == "Hi & bye"


@pytest.mark.parametrize("raw", [None, "", " ", "N/A", "na", "TBD", "-", "000", "none"])
def test_placeholder_requisitions_are_dropped(raw):
    assert clean_requisition(raw) is None


def test_parse_ts():
    assert parse_ts(1764000000000).year == 2025
    assert parse_ts("2026-12-01T10:00:00-05:00").hour == 15
    assert parse_ts("garbage") is None


# ---------------- Greenhouse ----------------


def test_greenhouse_normalization():
    gh = GreenhouseAdapter(fetcher_for(fixture_router))
    postings = {p.posting_id: p for p in gh.list_postings(company())}
    a, b, c, d = postings["1001"], postings["1002"], postings["1003"], postings["1004"]
    assert a.group_key == b.group_key == "gh-internal:500"  # one job posted in two cities -> one canonical job
    assert a.requisition_id == "R-1001" and a.department == "Engineering"
    assert "alert" not in a.description_text and "Java 21 & Spring Boot" in a.description_text
    assert a.official_url == "https://job-boards.greenhouse.io/acmegh/jobs/1001"
    assert c.requisition_id is None and c.group_key == "gh-internal:600"
    assert c.official_url is None, "untrusted host must not become the official URL"
    assert c.workplace is Workplace.REMOTE
    assert d.workplace is Workplace.HYBRID and d.official_url == "https://acme.example/careers?gh_jid=1004"
    assert a.posted_at is not None and a.updated_at is not None


def test_greenhouse_shared_requisition_is_not_trusted():
    """Live finding 2026-12-13: an employer reused one requisition value across many jobs."""
    jobs = [
        {
            "id": i,
            "internal_job_id": 900 + i,
            "title": f"Role {i}",
            "requisition_id": "SHARED-1",
            "location": {"name": "Bengaluru"},
            "absolute_url": f"https://job-boards.greenhouse.io/acmegh/jobs/{i}",
        }
        for i in range(1, 5)
    ]
    gh = GreenhouseAdapter(fetcher_for(lambda r: httpx.Response(200, json={"jobs": jobs})))
    postings = gh.list_postings(company())
    assert len({p.group_key for p in postings}) == 4, "distinct jobs must stay distinct"
    assert all(p.requisition_id is None for p in postings)


def test_greenhouse_placeholder_location_falls_back_to_offices():
    """Live finding: Stripe reports location 'N/A' but lists offices."""
    jobs = [
        {
            "id": 1,
            "internal_job_id": 1,
            "title": "Software Engineer",
            "location": {"name": "N/A"},
            "offices": [{"id": 9, "name": "Bengaluru"}],
            "absolute_url": "https://job-boards.greenhouse.io/acmegh/jobs/1",
        }
    ]
    gh = GreenhouseAdapter(fetcher_for(lambda r: httpx.Response(200, json={"jobs": jobs})))
    assert gh.list_postings(company())[0].locations == ["Bengaluru"]


def test_greenhouse_single_and_bad_id():
    gh = GreenhouseAdapter(fetcher_for(fixture_router))
    assert gh.get_posting(company(), "1003").title == "Senior Platform Engineer"
    with pytest.raises(FetchError):
        gh.get_posting(company(), "../../x")


def test_greenhouse_schema_change_detected():
    gh = GreenhouseAdapter(fetcher_for(lambda r: httpx.Response(200, json={"postings": []})))
    with pytest.raises(FetchError) as e:
        gh.list_postings(company())
    assert e.value.status is AdapterStatus.PORTAL_CHANGED


def test_missing_tenant_unsupported():
    with pytest.raises(FetchError) as e:
        GreenhouseAdapter(fetcher_for(fixture_router)).list_postings(company(ats_tenant=None))
    assert e.value.status is AdapterStatus.UNSUPPORTED


# ---------------- Lever ----------------


def lever_company():
    return company("acmelever", ats_vendor="LEVER", ats_tenant="acmelever", allowed_destinations=["jobs.lever.co"])


def test_lever_normalization():
    postings = LeverAdapter(fetcher_for(fixture_router)).list_postings(lever_company())
    a = next(p for p in postings if p.title.startswith("Software Engineer"))
    assert a.workplace is Workplace.REMOTE
    assert a.locations == ["Bengaluru", "Remote - India"]
    assert a.group_key == f"lever:{a.posting_id}" and a.requisition_id is None
    assert "2+ years Java" in a.description_text and "Requirements" in a.description_text
    assert a.apply_url.endswith("/apply")
    b = next(p for p in postings if p.title == "Frontend Engineer")
    assert b.workplace is Workplace.ONSITE and b.apply_url is None


def test_lever_paginates():
    calls = []

    def handler(r):
        skip = int(r.url.params["skip"])
        calls.append(skip)
        n = PAGE if skip == 0 else 3
        items = [
            {"id": f"id-{skip + i}", "text": f"Job {skip + i}", "categories": {}, "hostedUrl": None} for i in range(n)
        ]
        return httpx.Response(200, json=items)

    postings = LeverAdapter(fetcher_for(handler)).list_postings(lever_company())
    assert calls == [0, PAGE] and len(postings) == PAGE + 3


# ---------------- Ashby ----------------


def test_ashby_filters_unlisted_and_normalizes():
    c = company("acmeashby", ats_vendor="ASHBY", ats_tenant="acmeashby", allowed_destinations=[])
    postings = AshbyAdapter(fetcher_for(fixture_router)).list_postings(c)
    assert [p.title for p in postings] == ["Backend Engineer (Remote, Global)"]
    p = postings[0]
    assert p.workplace is Workplace.REMOTE and p.locations == ["Remote", "India"]
    assert p.official_url.startswith("https://jobs.ashbyhq.com/acmeashby/")


# ---------------- manual URL parsing ----------------


def test_parse_known_ats_urls():
    companies = [company(), lever_company()]
    r = parse_job_url("https://job-boards.greenhouse.io/acmegh/jobs/1001#apply", companies)
    assert (r.ats, r.tenant, r.posting_id, r.company.company_id) == ("greenhouse", "acmegh", "1001", "acme")
    assert "#" not in r.url
    r = parse_job_url("https://jobs.lever.co/acmelever/0F1E2D3C-4B5A-6978-8A9B-0C1D2E3F4A5B/apply", companies)
    assert r.ats == "lever" and r.posting_id == "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"
    r = parse_job_url("https://acme.example/careers?gh_jid=1004", companies)
    assert (r.ats, r.posting_id) == ("greenhouse", "1004")
    r = parse_job_url("https://job-boards.greenhouse.io/unknownco/jobs/5", companies)
    assert r.company is None and r.tenant == "unknownco"


@pytest.mark.parametrize(
    "bad", ["http://acme.example/job", "javascript:alert(1)", "https://u:p@acme.example/", "https:///x"]
)
def test_parse_rejects_unsafe_urls(bad):
    with pytest.raises(UrlRejected):
        parse_job_url(bad, [company()])


# ---------------- recorded fixtures (owner-captured), if any ----------------

RECORDED = sorted((FIXTURES / "recorded").glob("*/*.json"))


@pytest.mark.skipif(not RECORDED, reason="no recorded fixtures yet (run scripts/capture_fixtures.py)")
@pytest.mark.parametrize("path", RECORDED, ids=lambda p: f"{p.parent.name}/{p.stem}")
def test_recorded_fixture_parses(path):
    ats, tenant = path.parent.name, path.stem
    payload = json.loads(path.read_text())
    handler = lambda r: httpx.Response(200, json=payload if not r.url.params.get("skip", "0") != "0" else [])  # noqa: E731
    adapters = {"greenhouse": GreenhouseAdapter, "lever": LeverAdapter, "ashby": AshbyAdapter}
    vendor = {"greenhouse": "GREENHOUSE", "lever": "LEVER", "ashby": "ASHBY"}[ats]
    c = company(tenant.replace("_", "-").lower(), ats_vendor=vendor, ats_tenant=tenant, allowed_destinations=[])
    postings = adapters[ats](fetcher_for(handler)).list_postings(c)
    assert postings, "recorded feed should contain jobs"
    assert len({p.posting_id for p in postings}) == len(postings)
    assert all(p.title and p.source_url.startswith("https://") for p in postings)
