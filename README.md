# Agentic-RAG

[![CI](https://github.com/n09tal/Agentic-RAG/actions/workflows/ci.yml/badge.svg)](https://github.com/n09tal/Agentic-RAG/actions/workflows/ci.yml)

An AI agent that answers questions about two headphones from 1,119 human-approved Amazon reviews
(Amazon Reviews 2023). Rates are counted in SQL and shown with their numerator and denominator, and every
quote links back to the original review.

**Live demo:** [rag.n09tal.me](https://rag.n09tal.me). The server runs during scheduled demos; at other times
the page says the demo is offline.

## What it does

Ask “Which has a higher complaint rate for comfort, the Sony WH-1000XM5 or the Sennheiser Momentum 4?” and
the page shows the agent's steps as they happen: it finds both products, counts the comfort complaints of each,
finds reviews that support the answer and checks the answer before showing it. The result: Sony, 115 of 797
labeled reviews (14.4%); Sennheiser, 28 of 322 (8.7%), with cited excerpts that open the full review.

- **Counts, not guesses.** Complaint rates come from SQL over review labels, one count per review. The model
  never estimates a percentage.
- **Checked answers.** Code checks every answer before it is shown: citations must come from this search and
  the right product, quotes must match the review word for word, and every number must follow from the
  counts. A failing answer goes back to the model, at most twice.
- **Clarifying questions.** An ambiguous name such as “Sony XM5” returns buttons to pick the model; follow-up
  questions stay with the same product.

## How it works

```mermaid
flowchart LR
    page["Web page<br/>Next.js on Vercel"] -->|question over HTTPS| api["FastAPI on AWS EC2<br/>limits, sessions, SSE"]
    api --> agent["LangGraph agent"]
    agent -->|function calling| gemini["Gemini"]
    agent -->|tool calls over MCP| tools["find_products<br/>get_aspect_stats<br/>search_reviews"]
    tools --> db[("PostgreSQL + pgvector<br/>reviews, labels, embeddings")]
    agent --> check["Answer checks"]
    check -->|progress and answer over SSE| page
```

| Tool | What it does |
|---|---|
| `find_products` | Maps a product name to its id; an unclear name returns candidates for the user to pick |
| `get_aspect_stats` | Counts negative, mixed and other labels for battery, noise cancellation or comfort, per review |
| `search_reviews` | Finds the review passages closest in meaning to the question (cosine distance in pgvector) |

The agent may call at most 6 tools per question, queries only confirmed products and stops after 90 seconds.
More: [agent](docs/agent.md), [tools](docs/tools.md), [database](docs/database.md).

## Evaluation

46 English questions of 7 kinds, with gold answers computed without the agent (separate SQL and keyword
checks). 13 of them were held out until the final run. Plain RAG (top 5 excerpts plus Gemini) and the agent use the same data and answer model.

| Held-out questions | Plain RAG | Agent |
|---|---|---|
| Handled correctly | 7/11 | 13/13 |
| Counts and rates correct | 0/5 | 5/5 |
| Citations that support their claim | 16/17 | 23/23 |
| Median seconds, Gemini requests per question | 3.6 s, 2 | 8.7 s, 3.5 |

Thirteen questions are a small sample, and the agent's failures are written up too:
[docs/evaluation.md](docs/evaluation.md#results).

## Tech stack

- **Agent:** LangGraph for the control flow, Gemini function calling, tools over MCP (Python SDK, stdio)
- **Models:** Gemini API via the Google Gen AI SDK: `gemini-3.5-flash-lite` for answers, `gemini-3.6-flash`
  for review labels, `gemini-embedding-2` for embeddings (1,536 dimensions)
- **Backend:** Python 3.12, FastAPI, Pydantic, psycopg, server-sent events
- **Database:** PostgreSQL 17 + pgvector
- **Frontend:** Next.js 16, React 19, TypeScript, Tailwind CSS
- **Deployment:** Docker, AWS (EC2, ECR, IAM, S3, Systems Manager, CloudFormation), Caddy for HTTPS, Vercel
- **CI/CD:** GitHub Actions runs the tests on every pull request; a merge into `main` builds the image, pushes it
  to ECR and deploys it to AWS with OIDC credentials (no stored AWS keys). Rollback redeploys an earlier image
  ([deploy/aws](deploy/aws/README.md#automatic-deploys)).
- **Tooling:** uv, npm, pytest, ESLint

## Getting started

The review data is not in the repository. Building the database needs the Amazon Reviews 2023 files
([data source](docs/data-source.md)) and a Gemini API key.

### Prerequisites

- [uv](https://docs.astral.sh/uv/)
- Node.js 22
- Docker Desktop

### 1. Start the database

```bash
cp .env.example .env        # replace the placeholder passwords (the owner's appears twice) and add GEMINI_API_KEY
docker compose up -d --wait
uv run python -m db.migrate   # create or update the tables
uv run python -m db.roles     # let the backend's read-only and session accounts log in
uv run python -m ingest.import_snapshot --data-dir <your data dir> --snapshot-id demo-v1
uv run python -m ingest.chunk_reviews --snapshot-id demo-v1
uv run python -m ingest.embed_chunks --snapshot-id demo-v1    # Gemini embeddings; resumes where it stopped
uv run python -m ingest.label_aspects --snapshot-id demo-v1   # Gemini review labels; resumes where it stopped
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

### Run the checks

```bash
uv run pytest                              # a scripted fake replaces Gemini; tests use a temporary database
cd frontend && npm run lint && npm run build
```

## Project layout

| Path | Purpose |
|---|---|
| `backend/api/` | HTTP API: questions with streamed progress, sessions, rate limits, products and reviews |
| `backend/agent/` | The agent: LangGraph graph, steps, answer checks and Gemini instructions |
| `backend/tools/amazon/` | The three agent tools |
| `backend/mcp/` | MCP server and client for the tools |
| `db/` | Database migrations and runtime accounts |
| `ingest/` | Building the data: review extraction, language screening, approval, snapshot, import, chunks, embeddings, labels |
| `evals/` | Questions with gold answers, scoring, the plain RAG and agent comparison and its results |
| `frontend/` | Next.js web page |
| `deploy/` | Backend Docker image and the AWS server |
| `tests/` | Unit and integration tests |

## Docs

- [Requirements: demo questions and answer shape](docs/requirements.md)
- [Data source: dataset, product choice, approval and snapshot](docs/data-source.md)
- [Database: schema, chunks, embeddings, labels and complaint rates](docs/database.md)
- [Agent tools](docs/tools.md)
- [Agent: graph, checks, streaming, sessions and limits](docs/agent.md)
- [Evaluation: questions, gold answers, scoring and results](docs/evaluation.md)
- [Deployment: backend image](deploy/README.md) and [the demo on AWS](deploy/aws/README.md)
