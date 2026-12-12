# Backend quickstart
From backend/:
```sh
python -m venv .venv
pip install -r requirements.txt
# Add ASI_ONE_API_KEY to your environment. Keep it private and out of Git.
# Optionally set ASI_ONE_MODEL (asi1, asi1-mini, or asi1-ultra).
# MODEL_ADVOCATE, MODEL_SKEPTIC, MODEL_RESEARCHER, MODEL_ANALYST,
# and MODEL_JUDGE can assign role-specific ASI:One variants.
uvicorn main:app --host 127.0.0.1 --port 8000
```
Open /docs for interactive API. The env example is a reference; the server reads shell environment variables, not dotenv files.

ASI:One inference uses the OpenAI-compatible endpoint at https://api.asi1.ai/v1. The default role assignments use asi1, asi1-mini, and asi1-ultra. An alternative OpenAI-compatible service can be configured with LLM_API_KEY, LLM_BASE_URL, and LLM_MODEL. Provider calls retry timeouts, connection errors, and transient HTTP status codes up to three attempts by default. Invalid credentials and other non-transient errors fail without retry. Offline mode is clearly labelled and is never used as a fallback by the ASI:One ACP handler.

POST /api/cases with {"question":"Review acquisition","documents":[{"id":"doc1","text":"Reported revenue £10m"},{"id":"doc2","text":"Reported revenue £7m"}]}. POST /api/cases/{id}/start, then subscribe to /api/cases/{id}/stream with EventSource. Events use named SSE types (not generic message): case_started, agent_argument, rebuttal, evidence_verified, verdict, action_proposed, error, done. Read verdict, evidence, actions and report separately. Evidence items carry IDs (E1…, quote checks) and numeric findings carry IDs (N1…); each investigation task records evidence_ids, owner (unassigned by default), status, created_at and approved_at. GET /api/cases/{id}/report returns a Markdown decision report. Approve an internal investigation task with POST /api/cases/{id}/actions/{action_id}/approve; repeated approval is idempotent (the response's newly_approved flag is false and no second action_completed event is emitted). SSE ends at debate completion; fetch actions after approval.

Agent Chat Protocol endpoints are /status and POST /chat. Configure AGENT_SEED_PHRASE and register the public HTTPS /chat URL through Agentverse before ASI:One can discover this agent. The ACP bridge accepts in-chat approve <task-id> and status <task-id> commands for internal investigation tasks. No registration has been performed yet.

Limitations: supplied-document exact quote matching is not factual verification or entailment checking. Deterministic numeric checks only flag explicitly labelled monetary amounts (revenue, profit, valuation, debt, cost) that differ across documents. No external browsing. No external messages are sent. Production API routes require API_ACCESS_TOKEN when ENVIRONMENT=production. SQLite storage on a free ephemeral host does not provide durable task persistence. Single-process development server; in-flight cases may be stranded by restart. Provider credentials, model access and endpoint require live verification. Do not put real confidential documents into a public demo.

Tests: `python -m unittest discover -v` from backend/ (offline; no credentials needed).
