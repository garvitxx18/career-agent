"""Deterministic ATS-friendly PDF (charter §8): one column, standard fonts, selectable text,
no tables/columns/images, no hidden text. Output bytes are reproducible for identical input
(reportlab invariant mode), so the artifact hash is stable and can be bound to an approval.
"""

from __future__ import annotations

import hashlib
import io
import re
from dataclasses import dataclass
from xml.sax.saxutils import escape

from pypdf import PdfReader
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import HRFlowable, KeepTogether, ListFlowable, ListItem, Paragraph, SimpleDocTemplate, Spacer

from career_agent.documents.resume import ResumeDocument, role_dates

FONT, BOLD = "Helvetica", "Helvetica-Bold"
_S = {
    "name": ParagraphStyle("name", fontName=BOLD, fontSize=17, leading=21, alignment=TA_CENTER),
    "contact": ParagraphStyle("contact", fontName=FONT, fontSize=9, leading=12, alignment=TA_CENTER),
    "h": ParagraphStyle("h", fontName=BOLD, fontSize=11, leading=14, spaceBefore=7, spaceAfter=2),
    "role": ParagraphStyle("role", fontName=BOLD, fontSize=10, leading=13, spaceBefore=3),
    "meta": ParagraphStyle("meta", fontName=FONT, fontSize=9, leading=12, textColor=colors.HexColor("#333333")),
    "body": ParagraphStyle("body", fontName=FONT, fontSize=9.6, leading=12.6),
}


@dataclass(frozen=True)
class RenderedResume:
    pdf: bytes
    sha256: str
    pages: int
    extracted_text: str


def _p(text: str, style: str) -> Paragraph:
    return Paragraph(escape(text), _S[style])


def _bullets(lines: list[str]) -> ListFlowable:
    return ListFlowable(
        [ListItem(_p(t, "body"), leftIndent=10, bulletColor=colors.black) for t in lines],
        bulletType="bullet",
        start="•",
        leftIndent=10,
        bulletFontSize=8,
    )


def _section(title: str) -> list[object]:
    return [_p(title.upper(), "h"), HRFlowable(width="100%", thickness=0.6, color=colors.black, spaceAfter=3)]


def render_pdf(doc: ResumeDocument) -> RenderedResume:
    buf = io.BytesIO()
    pdf = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=13 * mm,
        bottomMargin=13 * mm,
        title=f"{doc.name} - Resume",
        author=doc.name,
        invariant=1,
    )
    story: list[object] = [_p(doc.name, "name"), _p(doc.contact_line, "contact"), Spacer(1, 4)]
    if doc.summary:
        story += [*_section("Summary"), _bullets([t for _, t in doc.summary])]
    story += _section("Experience")
    for rb in doc.roles:
        r = rb.role
        kind = " (Internship)" if r.kind == "internship" and "intern" not in r.title.lower() else ""
        story.append(_p(f"{r.title}{kind}, {r.employer}", "role"))
        story.append(_p(f"{r.location + ' | ' if r.location else ''}{role_dates(r)}", "meta"))
        if rb.bullets:
            story.append(_bullets([t for _, t in rb.bullets]))
    if doc.projects:
        story += [*_section("Projects"), _bullets([t for _, t in doc.projects])]
    if doc.skills:
        story += _section("Skills")
        story += [_p(f"{label}: {', '.join(items)}", "body") for label, items in doc.skills]
    if doc.education:  # keep headings with their content (no orphaned headings)
        story.append(KeepTogether([*_section("Education"), *[_p(t, "body") for _, t in doc.education]]))
    if doc.awards:
        story.append(
            KeepTogether([*_section("Achievements"), _p(" | ".join(t.rstrip(".") for _, t in doc.awards), "body")])
        )
    pdf.build(story)
    data = buf.getvalue()
    reader = PdfReader(io.BytesIO(data))
    text = "\n".join(page.extract_text() or "" for page in reader.pages)
    return RenderedResume(data, hashlib.sha256(data).hexdigest(), len(reader.pages), text)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9€$₹%+]", "", s.lower())


def verify_extraction(doc: ResumeDocument, rendered: RenderedResume, max_pages: int = 2) -> list[str]:
    """ATS check: every line we put in must come back out of the PDF as text."""
    problems = []
    extracted = _norm(rendered.extracted_text)
    for line in [doc.name, *doc.all_lines(), *[rb.role.employer for rb in doc.roles]]:
        if _norm(line) not in extracted:
            problems.append(f"not_extractable:{line[:60]}")
    if rendered.pages > max_pages:
        problems.append(f"too_long:{rendered.pages}_pages")
    return problems
