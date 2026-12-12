# Backend quickstart
From backend/:
```sh
python -m venv .venv
pip install -r requirements.txt
# Export NEBIUS_API_KEY and NEBIUS_MODEL in your shell.
# Optionally export MODEL_ADVOCATE, MODEL_SKEPTIC, MODEL_RESEARCHER, MODEL_ANALYST, MODEL_JUDGE.
uvicorn main:app --host 127.0.0.1 --port 8000
```
Open /docs for interactive API. The env example is a reference; the server reads shell environment variables, not dotenv files.

POST /api/cases with {"question":"Review acquisition","documents":[{"id":"doc1","text":"Reported revenue £10m"},{"id":"doc2","text":"Reported revenue £7m"}]}. POST /api/cases/{id}/start, then subscribe to /api/cases/{id}/stream with EventSource. Events use named SSE types (not generic message): case_started, agent_argument, rebuttal, evidence_verified, verdict, action_proposed, error, done. Read verdict, evidence, actions and report separately. Approve an internal investigation task with POST /api/cases/{id}/actions/{action_id}/approve; repeated approval is idempotent. SSE ends at debate completion; fetch actions after approval.

Agentverse bridge should call these endpoints and poll verdict/actions, return results directly in ASI:One. No registration has been performed yet.

Limitations: supplied-document exact quote matching is not factual verification or entailment checking. No external browsing or deterministic numerical validator yet. No external messages are sent. No authentication or tenant isolation; use local demo only until access controls are implemented. Single-process development server; in-flight cases may be stranded by restart. Models and endpoint require live credential testing. Do not put real confidential documents into a public demo.
