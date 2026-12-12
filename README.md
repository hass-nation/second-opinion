# Second Opinion
Never trust a single intelligence.

NERDCONF hackathon project: adversarial AI decision assurance.

## MVP
Submit a case; run independent advocate, skeptic, researcher and analyst agents; cross-examine claims; verify evidence; produce an auditable verdict with dissent and unknowns. Stream events to a live debate arena. Compare against a single-model baseline.

## Stack
React + TypeScript + Vite, FastAPI + Pydantic, SSE, SQLite, Nebius OpenAI-compatible inference, Fetch.ai uAgents and Agent Chat Protocol. Use different available model families. Shelled integration pending verification.

## Workstreams
- ChatGPT: `feature/engine` — backend, orchestration, structured schemas, evidence validation, API.
- Claude: `feature/frontend` — frontend, live debate cards, evidence graph, verdict and baseline comparison.
- FreeBuff: `feature/integrations` — Fetch.ai registration and chat protocol, Nebius connectivity, tests, benchmark and deployment.
- Hassan: credentials, product direction, external testing and pitch.

## API contract
POST /api/cases (question, documents) -> {id}
POST /api/cases/{id}/start -> {status}
GET /api/cases/{id}/stream -> SSE events: case_started, agent_argument, rebuttal, evidence_verified, verdict, error, done.
GET /api/cases/{id}/verdict
GET /api/cases/{id}/evidence
GET /api/agents
GET /health

Agent output: agent, round, position, claims [{id, statement, evidence_ids, status}], rebuttals, missing_information, recommendation. Evidence status: verified, contradicted, unverified. Never fabricate citations or calibrated confidence scores.

## Six-hour proposed sprint
0–30m: contracts and credentials. 30–120m: parallel implementation. 120–180m: connect frontend and engine. 180–240m: evidence and baseline comparison. 240–300m: testing and deployment. 300–360m: demo and submission.

## Demo
Fictional acquisition documents contain contradictory revenue figures. Show independent analysis, rebuttal, evidence extraction, and a verdict requesting clarification. Run the same inputs through a single model and report actual results. Benchmark factual accuracy, false premises, citation support, abstention, latency and cost.

## Sponsor targets
Fetch.ai main challenge: real ASI:One discoverability and user interaction. Nebius: actual multi-model inference. Shelled: only if meaningful integration and eligibility verified. See https://innovationlab.fetch.ai/ and https://dev.nebius.com/token-factory.

## Collaboration
Separate branches and file ownership; coordinate API changes before merging. Never commit secrets. Use .env locally. No fabricated integrations or benchmark results. Clearly label synthetic demo data.

## Status
Planning only; implementation, sponsor eligibility and deployment not yet verified.

Research: https://arxiv.org/abs/2305.14325
