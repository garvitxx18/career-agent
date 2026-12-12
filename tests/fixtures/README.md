# Test fixtures

- `synthetic/`: hand-built responses that follow the documented Greenhouse, Lever and Ashby schemas, with deliberate edge cases (script tags, placeholder requisition ids, untrusted URL hosts, the same requisition in two cities, unlisted jobs, prompt-injection text). **Synthetic, not recorded.**
- `recorded/<ats>/<tenant>.json`: real public listing responses captured by the owner with `scripts/capture_fixtures.py` (read-only GETs to documented APIs). They are trimmed and contain only public employer data. Tests run every file found here automatically.
