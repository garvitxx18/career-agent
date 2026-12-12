# Career Agent

A private, single-user job discovery and application platform. It finds relevant roles on official career portals, matches them truthfully against a verified profile, prepares tailored resumes, and tracks outcomes. Every external action is gated on owner approval.

- **Charter and agent instructions:** [`CLAUDE.md`](CLAUDE.md)
- **Current status:** [`handover/STATUS.md`](handover/STATUS.md)
- **Plan:** [`docs/IMPLEMENTATION_PLAN.md`](docs/IMPLEMENTATION_PLAN.md)
- **Research:** [`docs/research/`](docs/research/) · **Decisions:** [`docs/adr/`](docs/adr/) · **Security:** [`docs/security/THREAT_MODEL.md`](docs/security/THREAT_MODEL.md)

Default mode is `DISCOVERY_ONLY`: no accounts, no drafts, no submissions.

Personal data lives only in git-ignored `config/private/`.
