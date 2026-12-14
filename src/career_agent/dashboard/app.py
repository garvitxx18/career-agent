"""Local dashboard (127.0.0.1 only): jobs inbox, job detail, import, Apply (assisted window), applications.

Server-rendered HTML; every value from jobs or employers is escaped. Each form carries a per-run CSRF token and
requests from other origins are refused, so another website open in the browser cannot press buttons here.
"""

from __future__ import annotations

import html
import secrets
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from career_agent.dashboard.coordinator import ApplyCoordinator
from career_agent.domain.enums import Actor, Mode
from career_agent.domain.models import Job
from career_agent.matching.prefilter import Gate, PrefilterResult
from career_agent.persistence.base import DocumentStore
from career_agent.pipeline import JOB_SUMMARIES, save_summary, summary_doc
from career_agent.workflows.discovery import DiscoveryService
from career_agent.workflows.service import APPLICATIONS, SettingsService

_TIER_ORDER = {"PRIORITY": 0, "STANDARD": 1, "REVIEW": 2, "SKIP": 3, None: 4}
_LOCAL = {"127.0.0.1", "localhost", "testserver"}

_CSS = """
body{font:14px -apple-system,system-ui,sans-serif;margin:0;color:#1f2937;background:#f8fafc}
header{background:#111827;color:#fff;padding:10px 20px;display:flex;gap:18px;align-items:center;flex-wrap:wrap}
header a{color:#e5e7eb;text-decoration:none}header b{margin-right:12px}
main{padding:16px 20px;max-width:1150px}
table{border-collapse:collapse;width:100%;background:#fff}th,td{padding:7px 9px;border-bottom:1px solid #e5e7eb;
text-align:left;vertical-align:top}th{background:#f3f4f6;font-weight:600}
.pill{display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;background:#e5e7eb}
.PRIORITY{background:#bbf7d0}.STANDARD{background:#dbeafe}.REVIEW{background:#fef3c7}.SKIP{background:#fee2e2}
button{background:#2563eb;color:#fff;border:0;border-radius:6px;padding:5px 11px;cursor:pointer}
button.secondary{background:#6b7280}button.warn{background:#b91c1c}
.msg{padding:9px 12px;border-radius:6px;background:#eef2ff;margin-bottom:12px}
.muted{color:#6b7280;font-size:12px}form.inline{display:inline}input[type=text],input[type=url]{padding:5px;width:260px}
nav.tabs a{margin-right:14px}
"""


def _e(v: object) -> str:
    return html.escape("" if v is None else str(v))


def create_dashboard(
    store: DocumentStore,
    settings: SettingsService,
    coordinator: ApplyCoordinator,
    discovery: DiscoveryService,
    company_names: dict[str, str],
    job_for: Callable[[str], Job | None],
) -> FastAPI:
    app = FastAPI(title="Career Agent", docs_url=None, redoc_url=None, openapi_url=None)
    token = secrets.token_urlsafe(24)

    def guard(request: Request, csrf: str) -> None:
        host = (request.url.hostname or "").lower()
        origin = request.headers.get("origin")
        if host not in _LOCAL or (origin and (urlsplit(origin).hostname or "") not in _LOCAL):
            raise HTTPException(403, "local requests only")
        if not secrets.compare_digest(csrf, token):
            raise HTTPException(403, "stale form: reload the page")

    def form(action: str, label: str, cls: str = "", **fields: str) -> str:
        hidden = "".join(f'<input type="hidden" name="{_e(k)}" value="{_e(v)}">' for k, v in fields.items())
        return (
            f'<form class="inline" method="post" action="{_e(action)}"><input type="hidden" name="csrf" '
            f'value="{token}">{hidden}<button class="{cls}">{_e(label)}</button></form>'
        )

    def page(title: str, body: str, msg: str | None = None) -> HTMLResponse:
        s = settings.get()
        mode = "Assisted" if s.mode is not Mode.DISCOVERY_ONLY else "Discovery only"
        pause = (
            form("/settings/pause", "Resume", "secondary", paused="false")
            if s.paused
            else form("/settings/pause", "Stop everything", "warn", paused="true")
        )
        toggle = form(
            "/settings/mode",
            "Switch to Assisted" if s.mode is Mode.DISCOVERY_ONLY else "Switch to Discovery only",
            "secondary",
            mode="ASSISTED" if s.mode is Mode.DISCOVERY_ONLY else "DISCOVERY_ONLY",
        )
        state = "<b style='color:#fca5a5'>STOPPED</b>" if s.paused else f"Mode: {mode}"
        note = f'<div class="msg">{_e(msg)}</div>' if msg else ""
        return HTMLResponse(
            f"<!doctype html><html><head><meta charset=utf-8><title>{_e(title)} · Career Agent</title>"
            f"<style>{_CSS}</style></head><body><header><b>Career Agent</b><a href='/'>Jobs</a>"
            f"<a href='/applications'>Applications</a><a href='/import'>Add a job</a><span>{state}</span>"
            f"{toggle}{pause}</header><main>{note}<h2>{_e(title)}</h2>{body}</main></body></html>"
        )

    # ----------------------------------------------------------------- jobs

    @app.get("/", response_class=HTMLResponse)
    def inbox(view: str = "top", msg: str | None = None) -> HTMLResponse:
        docs = store.list_where(JOB_SUMMARIES, "is_open", True, limit=10_000)
        applied = {d["job_id"]: d for d in store.list_where(APPLICATIONS, "candidate_id", "owner", limit=10_000)}
        if view == "held":
            rows = [d for d in docs if d["gate"] == "REVIEW" and not d["matched"]]
        elif view == "all":
            rows = [d for d in docs if d["gate"] != "SKIP"]
        else:
            rows = [
                d
                for d in docs
                if d["matched"] and d["gate"] != "SKIP" and d.get("tier") in ("PRIORITY", "STANDARD", "REVIEW")
            ]
        rows.sort(key=lambda d: (_TIER_ORDER.get(d.get("tier"), 4), -(d.get("score") or 0), d["title"]))
        tabs = (
            "<nav class=tabs><a href='/?view=top'>Top matches</a><a href='/?view=held'>Held for you "
            "(location / visa)</a><a href='/?view=all'>All not skipped</a></nav><br>"
        )
        lines = []
        for d in rows[:300]:
            tier = d.get("tier")
            badge = f'<span class="pill {_e(tier)}">{_e(tier)} {d["score"]:.0f}</span>' if d.get("score") else "-"
            app_doc = applied.get(d["job_id"])
            action = (
                f'<a href="/applications/{_e(app_doc["application_id"])}">{_e(app_doc["state"])}</a>'
                if app_doc
                else form(f"/apply/{d['job_id']}", "Apply")
            )
            why = "; ".join((d.get("match_reasons") or d.get("gate_reasons") or [])[:2])
            lines.append(
                f"<tr><td>{badge}</td><td><a href='/jobs/{_e(d['job_id'])}'>{_e(d['title'])}</a><div class=muted>"
                f"{_e(why)[:160]}</div></td><td>{_e(company_names.get(d['company_id'], d['company_id']))}</td>"
                f"<td>{_e(', '.join(d.get('locations') or [])[:60])}</td><td>{action}</td></tr>"
            )
        empty = (
            "<p>No jobs yet. Run <code>uv run python scripts/refresh.py</code>, or add one with "
            "<a href='/import'>Add a job</a>.</p>"
        )
        table = (
            (
                "<table><tr><th>Match</th><th>Job</th><th>Company</th><th>Location</th><th></th></tr>"
                + "".join(lines)
                + "</table>"
            )
            if lines
            else empty
        )
        return page(f"Jobs ({len(rows)})", tabs + table, msg)

    @app.get("/jobs/{job_id}", response_class=HTMLResponse)
    def job_detail(job_id: str) -> HTMLResponse:
        job = job_for(job_id)
        if job is None:
            raise HTTPException(404, "job not found")
        summ = store.get(JOB_SUMMARIES, job_id) or {}
        link = job.official_url if job.official_url and job.official_url.startswith("https://") else None
        reasons = "".join(
            f"<li>{_e(r)}</li>" for r in (summ.get("match_reasons") or []) + (summ.get("match_flags") or [])
        )
        body = (
            f"<p><b>{_e(company_names.get(job.company_id, job.company_id))}</b> · {_e(', '.join(job.locations))}"
            f"{f' · <a href="{_e(link)}" target=_blank rel=noopener>posting</a>' if link else ''}</p>"
            f"<p>Match: {_e(summ.get('tier'))} {_e(summ.get('score'))} · prefilter {_e(summ.get('gate'))} "
            f"{_e('; '.join(summ.get('gate_reasons') or []))}</p><ul>{reasons}</ul>"
            f"<p>{form(f'/apply/{job_id}', 'Apply')}</p>"
            f"<pre style='white-space:pre-wrap;background:#fff;padding:12px'>{_e(job.description_text[:6000])}</pre>"
        )
        return page(job.title, body)

    @app.get("/import", response_class=HTMLResponse)
    def import_form() -> HTMLResponse:
        body = (
            "<p>Paste a job link (Greenhouse, Lever, Ashby, or a page on a company site in the registry, "
            "e.g. Workday).</p><form method=post action=/import>"
            f"<input type=hidden name=csrf value='{token}'><p><input type=url name=url required placeholder="
            "'https://...'></p><p><input type=text name=title placeholder='Title (only for non-API sites)'></p>"
            "<p><input type=text name=location placeholder='Location, e.g. Bengaluru, India'></p>"
            "<button>Add</button></form>"
        )
        return page("Add a job", body)

    @app.post("/import")
    def import_job(
        request: Request, csrf: str = Form(""), url: str = Form(...), title: str = Form(""), location: str = Form("")
    ) -> RedirectResponse:
        guard(request, csrf)
        r = discovery.import_url(url, title=title or None, location=location or None)
        if r.job_id:
            job = job_for(r.job_id)
            if job is not None and store.get(JOB_SUMMARIES, job.job_id) is None:
                save_summary(store, summary_doc(job, PrefilterResult(Gate.REVIEW, ("added_by_you",), None, None), None))
            return RedirectResponse(f"/jobs/{r.job_id}", status_code=303)
        return RedirectResponse(f"/?msg={_q(r.detail or str(r.status))}", status_code=303)

    # --------------------------------------------------------------- apply

    @app.post("/apply/{job_id}")
    def apply(job_id: str, request: Request, csrf: str = Form("")) -> RedirectResponse:
        guard(request, csrf)
        r = coordinator.apply(job_id)
        if r.application_id:
            return RedirectResponse(f"/applications/{r.application_id}?msg={_q(r.message)}", status_code=303)
        return RedirectResponse(f"/?msg={_q(r.message)}", status_code=303)

    @app.get("/applications", response_class=HTMLResponse)
    def applications(msg: str | None = None) -> HTMLResponse:
        docs = sorted(
            store.list_where(APPLICATIONS, "candidate_id", "owner", limit=10_000),
            key=lambda d: d.get("updated_at", ""),
            reverse=True,
        )
        rows = []
        for d in docs:
            job = job_for(d["job_id"])
            rows.append(
                f"<tr><td><a href='/applications/{_e(d['application_id'])}'>{_e(job.title if job else d['job_id'])}"
                f"</a></td><td>{_e(company_names.get(d['company_id'], d['company_id']))}</td>"
                f"<td>{_e(d['state'])}</td><td class=muted>{_e(str(d.get('updated_at', ''))[:16])}</td></tr>"
            )
        table = (
            (
                "<table><tr><th>Job</th><th>Company</th><th>State</th><th>Updated (UTC)</th></tr>"
                + "".join(rows)
                + "</table>"
            )
            if rows
            else "<p>No applications yet.</p>"
        )
        return page("Applications", table, msg)

    @app.get("/applications/{application_id}", response_class=HTMLResponse)
    def application(application_id: str, msg: str | None = None) -> HTMLResponse:
        doc = store.get(APPLICATIONS, application_id)
        if doc is None:
            raise HTTPException(404, "application not found")
        job = job_for(doc["job_id"])
        sess: dict[str, Any] = coordinator.session(application_id) or {}
        parts = [f"<p>State: <b>{_e(doc['state'])}</b></p>"]
        if sess:
            parts.append(
                f"<p>Window: {_e(sess.get('status'))} · fields filled by Career Agent: {_e(sess.get('filled', 0))}</p>"
            )
            if sess.get("status") == "RUNNING":
                parts.append(
                    "<p class=muted>The browser window is open. Fill the orange fields, check everything, "
                    "then click Submit there. Reload this page afterwards.</p>"
                )
            drafted = sess.get("drafted") or []
            if drafted:
                parts.append(
                    "<p>Answers Gemini drafted from your profile (check them in the form):</p><ul>"
                    + "".join(f"<li>{_e(x)}</li>" for x in drafted)
                    + "</ul>"
                )
            left = sess.get("left_for_owner") or []
            if left:
                parts.append(
                    "<p>Questions left for you:</p><ul>" + "".join(f"<li>{_e(x)}</li>" for x in left) + "</ul>"
                )
            if sess.get("evidence"):
                ev = sess["evidence"]
                parts.append(f"<p>Confirmation seen: “{_e(ev.get('phrase'))}” on {_e(ev.get('confirmation_page'))}</p>")
            if sess.get("needs_owner_answer"):
                parts.append(
                    "<p><b>The window closed without a confirmation page. Did you submit it?</b></p>"
                    + form(f"/applications/{application_id}/answer", "Yes, I submitted it", submitted="yes")
                    + " "
                    + form(f"/applications/{application_id}/answer", "No, I didn't", "secondary", submitted="no")
                )
        if (
            doc["state"] not in ("SUBMISSION_CONFIRMED", "UNDER_REVIEW", "INTERVIEW", "REJECTED")
            and job
            and not sess.get("needs_owner_answer")
            and sess.get("status") != "RUNNING"
        ):
            parts.append(form(f"/apply/{job.job_id}", "Open the application window"))
        return page(job.title if job else application_id, "".join(parts), msg)

    @app.post("/applications/{application_id}/answer")
    def answer(
        application_id: str, request: Request, csrf: str = Form(""), submitted: str = Form(...)
    ) -> RedirectResponse:
        guard(request, csrf)
        r = coordinator.owner_answer(application_id, submitted == "yes")
        return RedirectResponse(f"/applications/{application_id}?msg={_q(r.message)}", status_code=303)

    # ------------------------------------------------------------ settings

    @app.post("/settings/pause")
    def pause(request: Request, csrf: str = Form(""), paused: str = Form(...)) -> RedirectResponse:
        guard(request, csrf)
        if paused == "true":
            settings.pause(Actor.OWNER)
        else:
            settings.resume(Actor.OWNER)
        return RedirectResponse("/", status_code=303)

    @app.post("/settings/mode")
    def mode(request: Request, csrf: str = Form(""), mode: str = Form(...)) -> RedirectResponse:
        guard(request, csrf)
        if mode not in (Mode.DISCOVERY_ONLY.value, Mode.ASSISTED.value):
            raise HTTPException(400, "unknown mode")  # AUTHORIZED_AUTO is never switched on from here
        settings.update(Actor.OWNER, mode=Mode(mode))
        return RedirectResponse("/", status_code=303)

    return app


def _q(text: str) -> str:
    return quote(text[:300])
