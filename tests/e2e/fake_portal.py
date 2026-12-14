"""Synthetic career portal for browser tests. Local only (127.0.0.1); every page is invented.

Records each write (POST) it receives so tests can prove what was or was not sent.
"""

from __future__ import annotations

import email
import email.policy
import hashlib
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

_STYLE = "<style>.hp{display:none}</style>"

_CORE = """
<label for="first_name">First Name *</label><input id="first_name" name="first_name" required>
<label for="last_name">Last Name *</label><input id="last_name" name="last_name" required>
<label for="email">Email *</label><input id="email" name="email" type="email" required>
<label for="phone">Phone</label><input id="phone" name="phone" type="tel">
"""

_REST = """
<label for="resume">Resume/CV *</label><input id="resume" name="resume" type="file" accept=".pdf" required>
<label for="linkedin">LinkedIn Profile</label><input id="linkedin" name="linkedin" type="url">
<label for="notice">Notice period *</label>
<select id="notice" name="notice" required><option value="">Select...</option>
  <option>Immediately</option><option>15 days</option><option>30 days</option><option>60 days</option></select>
<fieldset><legend>Will you now or in the future require visa sponsorship? *</legend>
  <label><input type="radio" name="sponsorship" value="yes" required> Yes</label>
  <label><input type="radio" name="sponsorship" value="no"> No</label></fieldset>
<div id="visa_box" style="display:none"><label for="visa_type">Which visa type would you need? *</label>
  <input id="visa_type" name="visa_type"></div>
<label for="gender">Gender</label><select id="gender" name="gender"><option value="">Select...</option>
  <option>Decline to self-identify</option><option>Female</option><option>Male</option></select>
<label><input type="checkbox" id="consent" name="consent" required> I agree to the privacy notice *</label>
<div class="hp"><label for="company_website">Company website</label><input id="company_website" name="company_website"></div>
<script>
for (const r of document.querySelectorAll('input[name=sponsorship]')) r.addEventListener('change', () => {
  const yes = document.querySelector('input[name=sponsorship][value=yes]').checked;
  document.getElementById('visa_box').style.display = yes ? 'block' : 'none';
  document.getElementById('visa_type').required = yes;
});
</script>
"""


def _page(title: str, body: str) -> str:
    return f"<!doctype html><html><head><title>{title}</title>{_STYLE}</head><body><h1>{title}</h1>{body}</body></html>"


def _form(action: str, inner: str) -> str:
    return (
        f'<form method="post" action="{action}" enctype="multipart/form-data">{inner}'
        '<button type="submit">Submit Application</button></form>'
    )


PAGES: dict[str, str | None] = {
    "/job/simple": _page("Backend Engineer - Fakeco", _form("/apply", _CORE + _REST)),
    "/job/slow": _page("Backend Engineer - Slowco", _form("/apply-slow", _CORE + _REST)),
    "/job/multistep": _page(
        "Platform Engineer - Stepco",
        """
<form method="post" action="/apply" enctype="multipart/form-data">
 <div id="s1">"""
        + _CORE
        + """<button type="button" id="next">Next</button></div>
 <div id="s2" style="display:none">"""
        + _REST
        + """<button type="submit">Submit Application</button></div>
</form>
<script>document.getElementById('next').onclick = () => {
  document.getElementById('s1').style.display='none'; document.getElementById('s2').style.display='block'; };</script>""",
    ),
    "/job/captcha": _page(
        "Engineer - Captchaco", _form("/apply", _CORE + '<div class="g-recaptcha" data-sitekey="fake"></div>')
    ),
    "/job/login": _page(
        "Sign in - Loginco",
        _form(
            "/login",
            '<label for="u">Email</label><input id="u" type="email">'
            '<label for="pw">Password</label><input id="pw" type="password">',
        ),
    ),
    "/job/unknown": _page(
        "Engineer - Askco",
        _form(
            "/apply",
            _CORE + '<label for="why">Why do you want to work here? *</label>'
            '<textarea id="why" name="why" required></textarea>',
        ),
    ),
    "/job/combobox": _page(
        "Engineer - Comboco",
        _form(
            "/apply",
            _CORE
            + """
<label id="country_lbl">Country *</label>
<input id="country" role="combobox" aria-labelledby="country_lbl" aria-required="true" aria-controls="country_list" autocomplete="off">
<ul id="country_list" role="listbox" style="display:none"></ul>
<script>
const all = ['India', 'Indonesia', 'Ireland']; const box = document.getElementById('country'); const list = document.getElementById('country_list');
box.addEventListener('input', () => { list.innerHTML=''; for (const c of all.filter(x => x.toLowerCase().startsWith(box.value.toLowerCase()))) {
  const li = document.createElement('li'); li.setAttribute('role','option'); li.textContent=c;
  li.onclick = () => { box.value = c; list.style.display='none'; }; list.appendChild(li); } list.style.display = 'block'; });
</script>""",
        ),
    ),
    "/job/noform": _page("About us", "<p>We are hiring. No application form here.</p>"),
    "/thanks": _page("Application received", "<p>Thank you for applying! We have received your application.</p>"),
}


_COMBO_JS = """<script>
for (const box of document.querySelectorAll('input[role=combobox][data-options]')) {
  const list = document.getElementById(box.getAttribute('aria-controls'));
  const opts = box.dataset.options.split('|');
  box.addEventListener('input', () => {
    list.innerHTML = '';
    for (const c of opts.filter(x => x.toLowerCase().startsWith(box.value.toLowerCase()))) {
      const li = document.createElement('li'); li.setAttribute('role', 'option'); li.textContent = c;
      li.onclick = () => { box.value = c; list.style.display = 'none'; }; list.appendChild(li);
    }
    list.style.display = 'block';
  });
}
</script>"""


def _combo(fid: str, label: str, options: list[str], required: bool) -> str:
    star = " *" if required else ""
    req = ' aria-required="true"' if required else ""
    return (
        f'<div><label id="{fid}_lbl" for="{fid}">{label}{star}</label>'
        f'<input id="{fid}" role="combobox" aria-labelledby="{fid}_lbl" aria-controls="{fid}_list"{req}'
        f' autocomplete="off" data-options="{"|".join(options)}">'
        f'<ul id="{fid}_list" role="listbox" style="display:none"></ul></div>'
    )


# Modelled on the structure observed on a Greenhouse hosted board form (2026-12-14): an upload whose input is
# labelled by its "Attach" button, yes/no questions as comboboxes, a long agreements question.
PAGES["/job/gh-style"] = _page(
    "Backend Engineer - Greenco",
    _form(
        "/apply",
        _CORE
        + """
<div class="file-upload"><div id="upload-label-resume" class="label">Resume/CV *</div>
  <label class="btn">Attach<input id="resume" name="resume" type="file" style="position:absolute;width:1px;height:1px;opacity:0"></label></div>
<div class="file-upload"><div id="upload-label-cover_letter" class="label">Cover Letter</div>
  <button type="button" id="cl_manual">Enter manually</button>
  <label class="btn">Attach<input id="cover_letter" name="cover_letter" aria-labelledby="cl_manual" type="file" style="position:absolute;width:1px;height:1px;opacity:0"></label></div>
"""
        + _combo(
            "q_agreements",
            "Are you subject to any employment agreements and/or post-employment restrictions "
            "(such as a non-compete) with your current employer?",
            ["Yes", "No"],
            True,
        )
        + _combo(
            "q_sponsor",
            "Will you now or in the future require sponsorship for a visa to remain in your country?",
            ["Yes", "No"],
            True,
        )
        + _combo("q_country", "What is your current country of residence?", ["Canada", "India", "Poland"], True)
        + _combo("phone_country", "Country", ["Indonesia +62", "India +91", "Ireland +353"], False)
        + _combo("q_gender", "Gender", ["Decline to self-identify", "Female", "Male"], False)
        + _combo(
            "q_veteran",
            "Veteran Status",
            ["I am a protected veteran", "I am not a protected veteran", "I don't wish to answer"],
            False,
        ),
    )
    + _COMBO_JS,
)

# Modelled on a Lever apply page: captions wrap the input with a ✱ marker and widget/status text.
PAGES["/job/lever-style"] = _page(
    "fraud engineer - Leverco",
    _form(
        "/apply",
        """
<label><div class="application-label">Resume/CV <span class="required">✱</span></div>
  <span class="btn">ATTACH RESUME/CV</span><input id="lv_resume" name="resume" type="file" style="opacity:0;width:1px">
  <span class="status" style="display:none">Couldn't auto-read resume.</span></label>
<label><div class="application-label">Full name<span class="required">✱</span></div><input name="name" required></label>
<label><div class="application-label">Email<span class="required">✱</span></div><input name="email" type="email" required></label>
<label><div class="application-label">Current location</div><input name="location">
  <div class="dropdown" style="display:none">No location found. Try entering a different location</div></label>
<label><div class="application-label">Current company</div><input name="org"></label>
""",
    ),
)

PAGES["/gh-board"] = _page(
    "Jobs at Greenco",
    '<label for="s">Search</label><input id="s">' + _combo("dept", "Department", ["Engineering"], False) + _COMBO_JS,
)


# Modelled on a Workday-style candidate flow: sign-in page, then multi-step pages reached with Next,
# labels with <abbr>*</abbr>, and button dropdowns (aria-haspopup="listbox") showing "Select One".
_WD_LISTBOX_JS = """<script>
for (const b of document.querySelectorAll('button[aria-haspopup=listbox]')) {
  const list = document.getElementById(b.getAttribute('aria-controls'));
  b.addEventListener('click', () => { list.hidden = !list.hidden; });
  for (const li of list.querySelectorAll('[role=option]')) li.addEventListener('click', () => {
    b.textContent = li.textContent; b.setAttribute('data-value', li.textContent); list.hidden = true;
    const h = document.getElementById(b.id + '_value'); if (h) h.value = li.textContent;
  });
}
</script>"""


def _wd_listbox(fid: str, label: str, options: list[str], required: bool) -> str:
    star = "<abbr>*</abbr>" if required else ""
    opts = "".join(f'<li role="option">{o}</li>' for o in options)
    return (
        f'<div><label id="{fid}_lbl">{label}{star}</label>'
        f'<button type="button" id="{fid}" aria-haspopup="listbox" aria-labelledby="{fid}_lbl" '
        f'aria-controls="{fid}_list"{' aria-required="true"' if required else ""}>Select One</button>'
        f'<ul id="{fid}_list" role="listbox" hidden>{opts}</ul>'
        f'<input type="hidden" name="{fid}" id="{fid}_value"></div>'
    )


PAGES["/wd/job"] = _page("Software Engineer - Workco", '<p>Build services.</p><a id="apply" href="/wd/login">Apply</a>')
PAGES["/wd/login"] = _page(
    "Sign In - Workco",
    """
<label for="wd_email">Email Address<abbr>*</abbr></label><input id="wd_email" type="email" aria-required="true">
<label for="wd_pw">Password<abbr>*</abbr></label><input id="wd_pw" type="password" aria-required="true">
<button type="button" id="signin" onclick="location.href='/wd/apply/1'">Sign In</button>""",
)
PAGES["/wd/apply/1"] = _page(
    "My Information - Workco",
    """
<label for="input-1">Given Name(s)<abbr>*</abbr></label><input id="input-1" aria-required="true">
<label for="input-2">Family Name<abbr>*</abbr></label><input id="input-2" aria-required="true">
<label for="input-3">Email Address<abbr>*</abbr></label><input id="input-3" type="email" aria-required="true">
<label for="input-4">Phone Number<abbr>*</abbr></label><input id="input-4" type="tel" aria-required="true">
"""
    + _wd_listbox("wd_country", "Country", ["Canada", "India", "Poland"], True)
    + """
<button type="button" id="next" onclick="location.href='/wd/apply/2'">Save and Continue</button>"""
    + _WD_LISTBOX_JS,
)
PAGES["/wd/apply/2"] = _page(
    "Application Questions - Workco",
    """
<form method="post" action="/wd/submit" enctype="multipart/form-data">
"""
    + _wd_listbox(
        "wd_sponsor",
        "Will you now or in the future require sponsorship for a visa to remain in your current location?",
        ["Yes", "No"],
        True,
    )
    + """
<div><div id="resume_caption">Resume/CV<abbr>*</abbr></div>
  <label>Select files<input id="wd_resume" name="resume" type="file" style="opacity:0;width:1px"></label></div>
<label for="input-9">How did you hear about us?</label><input id="input-9" name="source">
<label for="input-10">Why are you interested in this role?<abbr>*</abbr></label><textarea id="input-10" name="why" aria-required="true"></textarea>
<button type="submit">Submit</button></form>"""
    + _WD_LISTBOX_JS,
)
PAGES["/wd/done"] = _page("Done - Workco", "<p>Congratulations! Your application has been submitted.</p>")


# Consent banners and pop-ups seen on career sites: they cover the form until answered.
_OVERLAY = (
    "position:fixed;inset:0;background:rgba(0,0,0,.45);z-index:9999;display:flex;align-items:flex-end;"
    "justify-content:center"
)


def _consent_page(title: str, banner: str) -> str:
    form = (
        _form(
            "/apply",
            _CORE
            + _combo("q_country", "What is your current country of residence?", ["Canada", "India", "Poland"], True),
        )
        + _COMBO_JS
    )
    script = """<script>window.__consent = null;
for (const b of document.querySelectorAll('[data-choice]')) b.addEventListener('click', () => {
  window.__consent = b.dataset.choice; document.getElementById('overlay').remove(); });</script>"""
    return _page(title, form + banner + script)


PAGES["/job/cookies-onetrust"] = _consent_page(
    "Engineer - Trustco",
    f"""
<div id="overlay" class="onetrust-pc-dark-filter" style="{_OVERLAY}"><div id="onetrust-banner-sdk" style="background:#fff;padding:20px">
<p>We use cookies to personalise content. See our privacy notice.</p>
<button id="onetrust-accept-btn-handler" data-choice="accepted">Accept All Cookies</button>
<button id="onetrust-reject-all-handler" data-choice="rejected">Reject All</button></div></div>""",
)
PAGES["/job/cookies-generic"] = _consent_page(
    "Engineer - Genco",
    f"""
<div id="overlay" style="{_OVERLAY}"><div style="background:#fff;padding:20px"><p>This site uses cookies for analytics.</p>
<a href="#" role="button" data-choice="accepted">Accept all</a>
<a href="#" role="button" data-choice="rejected">Accept only necessary</a></div></div>""",
)
PAGES["/job/cookies-accept-only"] = _consent_page(
    "Engineer - Okco",
    f"""
<div id="overlay" style="{_OVERLAY}"><div style="background:#fff;padding:20px"><p>We use cookies to run this site.</p>
<button id="ok" data-choice="accepted">Accept</button></div></div>""",
)
PAGES["/job/popup-alerts"] = _consent_page(
    "Engineer - Popco",
    f"""
<div id="overlay" style="{_OVERLAY}"><div style="background:#fff;padding:20px"><p>Get job alerts by email!</p>
<button id="close-popup" data-choice="closed">No thanks</button></div></div>""",
)


# Company career pages that sit in front of the real form (like coinbase.com/careers/positions/...).
_NAV = '<nav><a href="/co/signin">Sign in</a> <a href="/co/start">Get started</a> <a href="/co/jobs">Back to jobs</a></nav>'
PAGES["/co/job"] = _page(
    "Software Engineer, Security Platform",
    _NAV + '<p>Remote - India</p><a class="btn" href="/co/apply">Apply now</a><p>We build the future of finance.</p>',
)
PAGES["/co/apply"] = _page("Apply - Coco", '<iframe src="/job/simple?embedded=1" width="900" height="900"></iframe>')
PAGES["/co/job-odd"] = _page("Software Engineer", _NAV + '<a href="/job/simple">Join us for this role &rarr;</a>')
PAGES["/co/signin"] = _page(
    "Sign in",
    '<label for="si_email">Email</label><input id="si_email" type="email">'
    '<label for="si_pw">Password</label><input id="si_pw" type="password">',
)
PAGES["/co/job-offsite"] = None  # built at request time (needs the port)


@dataclass
class Submission:
    path: str
    fields: dict[str, str]
    files: dict[str, str]  # field -> sha256


@dataclass
class FakePortal:
    host: str = "127.0.0.1"
    port: int = 0
    submissions: list[Submission] = field(default_factory=list)
    _server: ThreadingHTTPServer | None = None

    @property
    def base(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def netloc(self) -> str:
        return f"{self.host}:{self.port}"

    def start(self) -> FakePortal:
        portal = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_: Any) -> None:
                pass

            def _send(self, code: int, body: str = "", headers: dict[str, str] | None = None) -> None:
                data = body.encode()
                self.send_response(code)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                path = self.path.split("?")[0]
                if path == "/job/closed":  # Greenhouse sends closed jobs to the board
                    self._send(302, headers={"Location": "/gh-board?error=true"})
                elif path == "/job/redirect":
                    self._send(302, headers={"Location": f"http://localhost:{portal.port}/job/simple"})
                elif path == "/job/race":  # typing in the first field sends the page to another site
                    other = f"http://localhost:{portal.port}/job/simple"
                    self._send(
                        200,
                        _page(
                            "Engineer - Raceco",
                            _form("/apply", _CORE)
                            + f"<script>first_name.addEventListener('input', () => location.href = '{other}');</script>",
                        ),
                    )
                elif path == "/co/job-offsite":
                    self._send(
                        200, _page("Engineer", f'<a href="http://localhost:{portal.port}/job/simple">Apply now</a>')
                    )
                elif path in PAGES:
                    self._send(200, PAGES[path] or "")
                else:
                    self._send(404, "not found")

            def do_POST(self) -> None:
                raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                msg = email.message_from_bytes(
                    b"Content-Type: " + self.headers.get("Content-Type", "").encode() + b"\r\n\r\n" + raw,
                    policy=email.policy.HTTP,
                )
                fields, files = {}, {}
                if msg.is_multipart():
                    for part in msg.iter_parts():
                        name = part.get_param("name", header="content-disposition")
                        payload = part.get_payload(decode=True) or b""
                        if part.get_filename():
                            files[str(name)] = hashlib.sha256(payload).hexdigest()
                        else:
                            fields[str(name)] = payload.decode(errors="replace")
                portal.submissions.append(Submission(self.path, fields, files))
                if self.path == "/wd/submit":
                    self._send(303, headers={"Location": "/wd/done"})
                    return
                if self.path == "/apply-slow":
                    time.sleep(3)
                    self._send(200, _page("Processing", "<p>Please wait...</p>"))
                else:
                    self._send(303, headers={"Location": "/thanks"})

        self._server = ThreadingHTTPServer((self.host, 0), Handler)
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()
