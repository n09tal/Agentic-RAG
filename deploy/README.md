# Deployment

## The backend image
[`Dockerfile`](Dockerfile) builds one image with the FastAPI app and the MCP tool server. The app starts
the tool server as a child process for each question, so both always run the same code version.

| In the image | Not in the image |
|---|---|
| `backend/`, `db/` (migrations), `ingest/` (shared text helpers), the locked dependencies | `.env`, raw data, tests, evaluations, the frontend |

[`.dockerignore`](../.dockerignore) lists what may enter the image; everything else is left out.
The app runs as an unprivileged user on port 8000. Docker checks `/health` every 30 s (every 2 s while
starting) and marks the container `unhealthy` after three failures.

Build from the repository root, with a version tag:

```bash
docker build -f deploy/Dockerfile -t agentic-rag-backend:<version> .
```

## Settings
The container reads its settings from environment variables, never from `.env`. Copy
[`backend.env.example`](backend.env.example) to `deploy/backend.env` (git-ignored) and fill in the passwords.

- Inside a container, `127.0.0.1` is the container itself. On a development computer the database is
  `host.docker.internal`; on the server it is the `db` container ([aws/backend.env.example](aws/backend.env.example)).
- The running backend uses only `rag_readonly` and `rag_session`. `DATABASE_URL` is required by the
  settings but unused, so it gets the read-only account; the owner password is never in the container.

## Run it locally

```bash
docker run -d --name agentic-rag-backend -p 127.0.0.1:8000:8000 --env-file deploy/backend.env agentic-rag-backend:<version>
docker ps          # STATUS shows (healthy) after a few seconds
docker logs agentic-rag-backend
docker rm -f agentic-rag-backend
```

The web page at `http://localhost:3000` works with the container as with `uvicorn`.

## Migrations
Migrations need the owner account. Its URL goes in a file of its own, `deploy/owner.env` (git-ignored,
one line `DATABASE_URL=...`), which only the migration command reads:

```bash
docker run --rm --env-file deploy/owner.env agentic-rag-backend:<version> python -m db.migrate
```

## On AWS
The demo runs on one EC2 server: [aws/README.md](aws/README.md).

## The web page on Vercel
The page is at `https://rag.n09tal.me`, and also at Vercel's own address `https://agentic-rag-delta.vercel.app`.
Vercel builds it from `frontend/` on every push to `main`; there is nothing to run by hand.

Set up once in Vercel: import the GitHub repository, set the root directory to `frontend`, and add the
environment variable `NEXT_PUBLIC_API_BASE_URL=https://api.n09tal.me`. The page gets it when it is built,
so a change needs a new deployment. It holds only the API address, never a key.

The short address: add `rag.n09tal.me` under the project's Domains in Vercel, then add the CNAME record
that Vercel shows (host `rag`) at the domain's DNS provider. Vercel gets the certificate by itself.

The API answers only pages listed in `FRONTEND_ORIGINS` of `deploy/aws/backend.env`. After a change there,
run `bash deploy/aws/server.sh deploy`. Preview deployments of other branches have other addresses, so
they cannot call the API.

While the server is stopped, the page says the demo is offline. Requests give up after 10 seconds, because
a stopped server never answers.
