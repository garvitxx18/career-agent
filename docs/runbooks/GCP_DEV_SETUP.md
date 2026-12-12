# GCP dev project for real Gemini calls (owner runs on the Mac)

**Scope:** one project; Vertex AI API and the Billing Budget API enabled; one budget alert; local ADC sign-in; Vertex data caching disabled.
**Not included:** service accounts, keys, IAM changes, Cloud Run, Firestore, or any other paid service. Those come with the M07 plan, which needs separate approval.
Commands verified against current docs on 2026-12-13 (sources at the end).

```bash
# 0) Isolated gcloud configuration so nothing touches your other projects/accounts
gcloud config configurations create career-agent
gcloud auth login                                   # sign in as the account that owns the billing
gcloud billing accounts list --filter=open=true     # copy the ACCOUNT_ID

export PROJECT_ID=career-agent-dev-gp27             # must be globally unique (gp26 is taken by the old account)
export BILLING=XXXXXX-XXXXXX-XXXXXX                 # REPLACE with the real ACCOUNT_ID

gcloud projects create $PROJECT_ID --name="Career Agent Dev"
gcloud config set project $PROJECT_ID               # only inside the career-agent configuration
gcloud billing projects link $PROJECT_ID --billing-account=$BILLING
gcloud services enable aiplatform.googleapis.com billingbudgets.googleapis.com --project=$PROJECT_ID

# Alerts only, they do not cap spend. Amount is in the billing account's currency (INR).
gcloud billing budgets create --billing-account=$BILLING --billing-project=$PROJECT_ID \
  --display-name="career-agent-dev monthly" --budget-amount=1000 \
  --filter-projects=projects/$PROJECT_ID --credit-types-treatment=exclude-all-credits \
  --threshold-rule=percent=0.5 --threshold-rule=percent=0.9 --threshold-rule=percent=1.0

# Local code calls Vertex AI as you. On the consent page TICK the Google Cloud permission box.
gcloud auth application-default login
gcloud auth application-default set-quota-project $PROJECT_ID

# Disable Vertex AI data caching for this project (privacy: no 24 h prompt cache)
curl -s -X PATCH \
  -H "Authorization: Bearer $(gcloud auth application-default print-access-token)" \
  -H "Content-Type: application/json" \
  "https://us-central1-aiplatform.googleapis.com/v1/projects/$PROJECT_ID/cacheConfig" \
  -d "{\"name\":\"projects/$PROJECT_ID/cacheConfig\",\"disableCache\":true}"
```

## Smoke test
```bash
echo "CA_GCP_PROJECT=$PROJECT_ID" >> .env
CA_GCP_PROJECT=$PROJECT_ID uv run python scripts/gemini_smoke.py
```
This sends one synthetic prompt (no personal data, including a fake prompt-injection line) to each candidate model. It prints availability, latency, tokens and estimated cost per model. Paste the output to Claude. It contains no secrets.

## Notes
- Switch back to your other work with `gcloud config configurations activate default`, and here with `gcloud config configurations activate career-agent`.
- Application Default Credentials are machine-wide. If another project on this Mac relies on ADC, re-run `gcloud auth application-default login` there when you switch.

## Undo
`gcloud projects delete $PROJECT_ID` removes everything. The budget lives on the billing account: `gcloud billing budgets list --billing-account=$BILLING`, then `delete`.

## Sources
- Budgets CLI: https://docs.cloud.google.com/sdk/gcloud/reference/billing/budgets/create
- Vertex AI data governance and caching: https://docs.cloud.google.com/vertex-ai/generative-ai/docs/data-governance
- Gen AI SDK on Vertex AI: https://docs.cloud.google.com/vertex-ai/generative-ai/docs/start
