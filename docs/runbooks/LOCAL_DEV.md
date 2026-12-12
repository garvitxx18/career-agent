# Local development (MacBook)

## One-time setup
```bash
brew install uv            # or: curl -LsSf https://astral.sh/uv/install.sh | sh
brew install --cask temurin   # Java 25+, needed only for the Firestore emulator
gcloud components install cloud-firestore-emulator beta
git clone https://github.com/garvitxx18/career-agent && cd career-agent
make setup
cp .env.example .env       # no secrets go in here
mkdir -p config/private    # git-ignored: your resume and profile live here
```

## Everyday commands
| Command | What it does |
|---|---|
| `make check` | lint + strict type check + tests (in-memory store) |
| `make emulator`, then `make test-firestore` in another terminal | Firestore contract tests against the local emulator |
| `make api` | Control plane at http://127.0.0.1:8000 (`/health`, `/settings`, `POST /settings/pause`, `/companies`, `/docs`) |

## Kill switch
`curl -X POST 127.0.0.1:8000/settings/pause -H 'content-type: application/json' -d '{"paused": true}'`

While paused, the policy engine denies every external action: discovery, LLM calls, account creation, drafts and submissions.

## Safety notes
- Tests never touch a real GCP project. Firestore tests run only when `FIRESTORE_EMULATOR_HOST` is set.
- The API refuses to start outside `CA_ENV=local` unless owner authentication is wired in (M06/M07).

## Discovery (M02)
| Command | What it does |
|---|---|
| `make capture` | Records real public listings from registry boards (Greenhouse/Lever) into `tests/fixtures/recorded/`, and probes the unverified Razorpay, PhonePe and Postman board tokens. Read-only GETs, 1 request/second per host. Paste `capture_summary.json` back to Claude. |
| `curl -X POST 127.0.0.1:8000/discovery/run/stripe` | One discovery run for a registry company (needs `make api` running) |
| `curl 127.0.0.1:8000/jobs` | Open canonical jobs |
| `curl -X POST 127.0.0.1:8000/jobs/import -H 'content-type: application/json' -d '{"url":"https://higher.gs.com/roles/177429","title":"GBM Associate SWE","location":"Bengaluru"}'` | Manual import. Known ATS URLs are fetched from the official API. Restricted portals (e.g. Goldman Sachs) are recorded from your metadata **without fetching**. Unknown hosts go to the pending registry. |

Discovery honours the kill switch and the registry's `discovery_permission`. Only `DOCUMENTED_PUBLIC_API` companies are ever fetched.
