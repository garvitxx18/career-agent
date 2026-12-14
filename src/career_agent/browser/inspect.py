"""Read a form's structure from the current page. Fixed, reviewed JavaScript only; never model output.

Reads labels, types, required flags and option texts. Never reads field VALUES (only whether filled,
in `filled_state`), so an inspection result contains no candidate data.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from playwright.async_api import Page

from career_agent.browser.schema import Blocker, FieldKind, FormField, FormSchema

_EXTRACT = r"""
() => {
  const vis = (el) => {
    if (el.type === 'file') {  // file inputs are often visually hidden behind a styled button
      const box = el.closest('label, div, fieldset') || el;
      return !!(box.offsetParent || box.getClientRects().length);
    }
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden') return false;
    if (el.closest('[hidden],[aria-hidden="true"]')) return false;
    return !!(el.offsetParent || el.getClientRects().length);
  };
  const clean = (t) => (t || '').replace(/\s+/g, ' ').trim();
  const byIds = (ids) => clean((ids || '').split(/\s+/).map(i => { const n = document.getElementById(i); return n ? (n.innerText || n.textContent) : ''; }).join(' '));
  const labelOf = (el) => {
    let t = byIds(el.getAttribute('aria-labelledby'));
    if (!t) t = clean(el.getAttribute('aria-label'));
    // innerText, not textContent: hidden helper text ("No location found", spinners) is excluded
    if (!t && el.labels && el.labels.length) t = clean(Array.from(el.labels).map(l => l.innerText).join(' '));
    if (!t) { const lab = el.closest('label'); if (lab) t = clean(lab.innerText); }
    if (!t) t = clean(el.getAttribute('placeholder'));
    if (el.type === 'file' && (!t || GENERIC.test(t))) t = nearbyLabel(el) || t;
    return t;
  };
  // Upload widgets often label the input with its button text ("Attach"); find the field's real caption.
  const GENERIC = /^(attach|upload|choose( a)? file|browse|drop|select file|enter manually|google drive|dropbox)/i;
  const nearbyLabel = (el) => {
    let node = el.parentElement;
    for (let i = 0; i < 4 && node; i++, node = node.parentElement) {
      for (const c of node.querySelectorAll('label, legend, [id*="label"], [class*="label"], h3, h4')) {
        if (c.contains(el)) continue;
        const t = clean(c.innerText);
        if (t && !GENERIC.test(t) && t.length <= 120) return t;
      }
    }
    return '';
  };
  const groupLabel = (el) => {
    const grp = el.closest('[role="radiogroup"],[role="group"],fieldset');
    if (!grp) return '';
    let t = byIds(grp.getAttribute('aria-labelledby')) || clean(grp.getAttribute('aria-label'));
    if (!t) { const lg = grp.querySelector('legend'); if (lg) t = clean(lg.textContent); }
    return t;
  };
  const sel = (el) => {
    if (el.id) return '#' + CSS.escape(el.id);
    if (el.name) return el.tagName.toLowerCase() + '[name="' + CSS.escape(el.name) + '"]';
    return null;
  };
  const out = []; const groups = {};
  for (const el of document.querySelectorAll('input, select, textarea, [role="combobox"], button[aria-haspopup="listbox"]')) {
    if (el.tagName === 'INPUT' && ['hidden','submit','button','reset','image'].includes(el.type)) continue;
    if (el.disabled || !vis(el)) continue;
    const required = !!(el.required || el.getAttribute('aria-required') === 'true');
    if (el.type === 'radio' || (el.type === 'checkbox' && el.name && document.querySelectorAll('input[type=checkbox][name="' + CSS.escape(el.name) + '"]').length > 1)) {
      const k = el.type + ':' + el.name;
      if (!groups[k]) { groups[k] = {key: 'input[name="' + CSS.escape(el.name) + '"]', label: groupLabel(el) || el.name, kind: el.type, required: false, options: []}; out.push(groups[k]); }
      groups[k].required = groups[k].required || required;
      groups[k].options.push(labelOf(el) || el.value);
      continue;
    }
    const key = sel(el); if (!key) continue;
    const listy = el.getAttribute('role') === 'combobox' || el.getAttribute('aria-haspopup') === 'listbox';
    const kind = listy && el.tagName !== 'SELECT' ? 'combobox'
      : el.tagName === 'SELECT' ? 'select' : el.tagName === 'TEXTAREA' ? 'textarea' : (el.type || 'text');
    const f = {key, label: labelOf(el), kind, required, options: []};
    if (el.tagName === 'SELECT') f.options = Array.from(el.options).filter(o => o.value !== '').map(o => clean(o.textContent));
    if (el.type === 'file') { f.accept = el.getAttribute('accept'); f.multiple = el.multiple; }
    out.push(f);
  }
  const html = document.documentElement.innerHTML;
  const captcha = !!document.querySelector('.g-recaptcha, .h-captcha, .cf-turnstile, [data-sitekey], iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="turnstile"]');
  const buttons = Array.from(document.querySelectorAll('button, input[type=submit], [role=button]')).filter(vis);
  const txt = (b) => clean(b.textContent || b.value || b.getAttribute('aria-label'));
  const submit = buttons.find(b => /^(submit|apply|send)\b|submit application/i.test(txt(b)));
  const next = buttons.find(b => /^(next|continue|save and continue)\b/i.test(txt(b)));
  const iframeForm = Array.from(document.querySelectorAll('iframe')).some(f => /greenhouse|lever|ashby|workday|icims|apply/i.test(f.src || ''));
  return {fields: out, captcha, title: document.title, submit: submit ? txt(submit) : null, next: !!next, iframeForm, hasPassword: !!document.querySelector('input[type=password]')};
}
"""

_KINDS = {
    "text": FieldKind.TEXT,
    "search": FieldKind.TEXT,
    "email": FieldKind.EMAIL,
    "tel": FieldKind.TEL,
    "url": FieldKind.URL,
    "number": FieldKind.NUMBER,
    "date": FieldKind.DATE,
    "textarea": FieldKind.TEXTAREA,
    "select": FieldKind.SELECT,
    "combobox": FieldKind.COMBOBOX,
    "radio": FieldKind.RADIO,
    "checkbox": FieldKind.CHECKBOX,
    "file": FieldKind.FILE,
    "password": FieldKind.PASSWORD,
}


def _strip_required_marker(label: str) -> tuple[str, bool]:
    """'Name *' and Lever-style 'Full name✱ <widget text>': the marker means required; text after it is noise."""
    if "✱" in label:
        return label.split("✱", 1)[0].strip(), True
    star = label.rstrip().endswith("*")
    return label.rstrip(" *").strip(), star


async def inspect_form(page: Page) -> FormSchema:
    raw: dict[str, Any] = await page.evaluate(_EXTRACT)
    fields = []
    for f in raw["fields"]:
        label, star = _strip_required_marker(f["label"] or "")
        fields.append(
            FormField(
                key=f["key"],
                label=label[:300],
                kind=_KINDS.get(f["kind"], FieldKind.UNKNOWN),
                required=bool(f["required"]) or star,
                options=[o[:200] for o in f.get("options", [])][:200],
                accept=f.get("accept"),
                multiple=bool(f.get("multiple")),
            )
        )
    blockers = []
    if raw["captcha"]:
        blockers.append(Blocker.CAPTCHA)
    if raw["hasPassword"]:
        blockers.append(Blocker.LOGIN_REQUIRED)
    if not fields and raw["iframeForm"]:
        blockers.append(Blocker.IFRAME_FORM)
    elif not raw["submit"] and not raw["next"]:
        # No submit/next control: a listing or a closed job (Greenhouse redirects closed jobs to the board).
        blockers.append(Blocker.NO_FORM)
    parts = urlsplit(page.url)
    return FormSchema(
        url=f"{parts.scheme}://{parts.netloc}{parts.path}",
        host=parts.netloc,
        title=raw["title"][:200],
        fields=fields,
        blockers=blockers,
        submit_label=raw["submit"],
        has_next=bool(raw["next"]),
    )


_FILLED = r"""
(keys) => keys.map(k => {
  const els = Array.from(document.querySelectorAll(k));
  if (!els.length) return {key: k, present: false, filled: false, valid: false};
  const e = els[0];
  let filled;
  if (e.type === 'radio' || e.type === 'checkbox') filled = els.some(x => x.checked);
  else if (e.type === 'file') filled = e.files && e.files.length > 0;
  else if ((e.getAttribute('role') === 'combobox' || e.getAttribute('aria-haspopup') === 'listbox') && e.tagName !== 'INPUT')
    filled = !!(e.getAttribute('data-value') || (e.textContent.trim() && !/^select\b/i.test(e.textContent.trim())));
  else filled = (e.value || '').trim().length > 0;
  const valid = els.every(x => typeof x.checkValidity !== 'function' || x.checkValidity());
  return {key: k, present: true, filled, valid};
})
"""


async def filled_state(page: Page, keys: list[str]) -> list[dict[str, Any]]:
    """Per field: present / filled / browser-valid. Booleans only: no values leave the page."""
    result: list[dict[str, Any]] = await page.evaluate(_FILLED, keys)
    return result
