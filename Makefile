.PHONY: setup lint typecheck test test-firestore emulator api check capture

setup:            ## install pinned dev environment
	uv sync --group dev

lint:
	uv run ruff check . && uv run ruff format --check .

typecheck:
	uv run mypy

test:             ## unit + integration on the in-memory store
	uv run pytest -q

emulator:         ## local Firestore emulator (needs Java + gcloud component cloud-firestore-emulator)
	gcloud emulators firestore start --host-port=127.0.0.1:8080

test-firestore:   ## run in a second terminal while `make emulator` is running
	FIRESTORE_EMULATOR_HOST=127.0.0.1:8080 uv run pytest -q -m firestore tests/integration

api:              ## local control plane, bound to localhost only
	uv run uvicorn career_agent.api.app:create_app --factory --host 127.0.0.1 --port 8000

check: lint typecheck test

capture:          ## owner, on the Mac: record public listing fixtures (read-only GETs)
	uv run python scripts/capture_fixtures.py
