# Agentic-RAG

[![CI](https://github.com/n09tal/Agentic-RAG/actions/workflows/ci.yml/badge.svg)](https://github.com/n09tal/Agentic-RAG/actions/workflows/ci.yml)

An AI agent that answers questions about headphones using real Amazon reviews
(Amazon Reviews 2023). Every number is recomputable from the database, and every quote
links back to the original review.

> **Status:** ask a question in the web page and watch the agent's steps as they happen: it finds the product,
> counts complaints from review labels, finds supporting reviews, and checks its answer before showing it.
> Each rate shows its numerator and denominator, and each citation opens the original review with the quoted
> passage highlighted (snapshot `demo-v1`, 1,119 English reviews of two headphones). Follow-up questions stay
> with the same product, and an ambiguous model name is answered by clicking one of the candidates.
>
> **Live demo:** [rag.n09tal.me](https://rag.n09tal.me). The page is on Vercel and the API
> on AWS ([deploy](deploy/README.md)). The server runs during scheduled demos; otherwise the page says it is offline.
>
> **Evaluation:** on 13 held-out questions the agent handled 13/13 correctly and got 5/5 rates right; plain RAG
> handled 7/11 and gave no rate (0/5), since it only sees five excerpts. Details and failures:
> [docs/evaluation.md](docs/evaluation.md#results).

## Tech stack

- **Backend:** Python 3.12, FastAPI, Pydantic, psycopg
- **Database:** PostgreSQL 17 + pgvector, run with Docker Compose
- **Frontend:** Next.js 16, React 19, TypeScript, Tailwind CSS
- **Tooling:** uv, npm, pytest, ESLint
- **CI/CD:** GitHub Actions runs the tests on every pull request; a merge into `main` builds the image, pushes it
  to ECR and deploys it to AWS with OIDC credentials (no stored AWS keys). Rollback redeploys an earlier image
  ([deploy/aws](deploy/aws/README.md#automatic-deploys)).
- **Agent:** LangGraph for the control flow, Gemini function calling, tools over MCP (Python SDK, stdio)
- **Models:** Gemini API via the Google Gen AI SDK: `gemini-3.5-flash-lite` for answers, `gemini-3.6-flash` for review labels, `gemini-embedding-2` for embeddings (1,536 dimensions)

## Getting started

### Prerequisites

- [uv](https://docs.astral.sh/uv/)
- Node.js 22
- Docker Desktop

### 1. Start the database

```bash
cp .env.example .env        # replace the placeholder passwords (the owner's appears twice)
docker compose up -d --wait
uv run python -m db.migrate   # create or update the tables
uv run python -m db.roles     # let the backend's read-only and session accounts log in
uv run python -m ingest.import_snapshot --data-dir <your data dir> --snapshot-id demo-v1   # needs the local data, see docs/data-source.md
uv run python -m ingest.chunk_reviews --snapshot-id demo-v1
uv run python -m ingest.embed_chunks --snapshot-id demo-v1   # needs GEMINI_API_KEY in .env
```

### 2. Start the backend

```bash
uv sync
uv run uvicorn backend.api.main:app --reload
```

`http://127.0.0.1:8000/ready` should return `{"status":"ready","database":"ok"}`.

### 3. Start the frontend

```bash
cd frontend
cp .env.example .env.local
npm install
npm run dev
```

Open `http://localhost:3000` (use `localhost`, not `127.0.0.1`).

### 4. Check model access (uses Gemini API key)

Add `GEMINI_API_KEY` to `.env`, then:

```bash
uv run python -m backend.smoke_test --data-dir <your data dir> --snapshot-id demo-v1
```


### Run the checks

```bash
uv run pytest
cd frontend && npm run lint && npm run build
```

## Project layout

| Path | Purpose |
|---|---|
| `frontend/` | Next.js web app |
| `backend/api/` | FastAPI entry point |
| `backend/agent/` | The agent: LangGraph graph, state and Gemini instructions |
| `backend/tools/amazon/` | The three agent tools: find products, count complaints, search reviews |
| `backend/mcp/` | MCP server and client for the agent tools |
| `db/` | Database migrations |
| `ingest/` | Data import, chunking, embedding and aspect labeling |
| `tests/` | Unit and integration tests |
| `evals/` | Evaluation scripts, questions with gold answers, and results ([docs/evaluation.md](docs/evaluation.md)) |
| `deploy/` | Backend Docker image ([deploy/README.md](deploy/README.md)) and the AWS server ([deploy/aws/README.md](deploy/aws/README.md)) |

## Docs

- [Requirements: demo questions and answer shape](docs/requirements.md)
- [Database schema](docs/database.md)
- [Agent tools](docs/tools.md)
- [Agent](docs/agent.md)
- [Evaluation: questions, gold answers and scoring](docs/evaluation.md)
