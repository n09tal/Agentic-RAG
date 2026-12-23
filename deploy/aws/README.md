# The demo on AWS

The API of the demo runs on one EC2 server at `https://api.n09tal.me`. It is meant to be on only for
interviews and demos: start it before, stop it after. The web page is on Vercel
([../README.md](../README.md#the-web-page-on-vercel)); while the server is stopped it says the demo is offline.

| On the server (Docker Compose) | Elsewhere in AWS |
|---|---|
| `db`: PostgreSQL 17 with pgvector, data on the server's disk | ECR: the backend images, one per commit |
| `backend`: the image of [`deploy/Dockerfile`](../Dockerfile) | Parameter Store: the settings, encrypted |
| `caddy`: HTTPS with an automatic Let's Encrypt certificate | S3: a bucket that passes files to the server |

| File | What it is for |
|---|---|
| [`stack.yaml`](stack.yaml) | CloudFormation template: the server, its firewall, its role, a fixed address and the bucket |
| [`compose.yaml`](compose.yaml) | The three containers on the server |
| [`Caddyfile`](Caddyfile) | Caddy passes `https://<API_DOMAIN>` to the backend, without buffering the streamed answers |
| [`server.env.example`](server.env.example) | Domain and database owner password, copied to `server.env` (git-ignored) |
| [`backend.env.example`](backend.env.example) | Settings of the backend container, copied to `backend.env` (git-ignored) |
| [`server.sh`](server.sh) | Every step below, from the repository root: `bash deploy/aws/server.sh <command>` |

## Why one server
A managed database (RDS) is the usual choice for a service that is always on. This demo is on for a few
hours at a time, and a stopped RDS database starts again by itself after seven days. One server with the
database in a container starts and stops as one piece, and stopping it keeps the data.

The server has no SSH port. Commands reach it through AWS Systems Manager, and only ports 80 and 443 are open.
The containers cannot read the server's AWS credentials (IMDSv2 with a hop limit of 1).

## Cost
| State | About |
|---|---|
| Running (`t3.small`, disk, fixed address) | $0.03 an hour, $20 a month if never stopped |
| Stopped (disk and fixed address only) | $5 a month |

A budget in AWS Budgets sends an email when the month goes over its limit.

## What you need
- The AWS CLI v2, signed in (`aws login`), with a default region (`us-east-2` here)
- The Session Manager plugin for the AWS CLI
- Docker, and the local database of the [Getting started](../../README.md#getting-started) steps with the reviews in it
- A domain whose DNS you can edit
- A Gemini API key for the demo. A key of its own project keeps the demo's free quota apart from development.

## Set it up once
1. Create the image repository (once per account), then build and push the image of the current commit:
   ```bash
   aws ecr create-repository --repository-name agentic-rag-backend --image-tag-mutability IMMUTABLE
   bash deploy/aws/server.sh push
   ```
   The image is named after the commit, so `push` refuses uncommitted backend changes.
2. Write the two settings files with new random passwords:
   ```bash
   bash deploy/aws/server.sh init
   ```
   Change `API_DOMAIN` in `server.env` if the domain is not `api.n09tal.me`. Put the demo's key after
   `GEMINI_API_KEY=` in `deploy/aws/backend.env`.
3. Create the server. It prints the fixed address.
   ```bash
   bash deploy/aws/server.sh create
   ```
4. At the domain's DNS provider, add an A record from the API host name (`api`) to that address.
   Caddy can get its certificate only after this record exists.
5. Send the settings, start the containers, create the tables and the database accounts:
   ```bash
   bash deploy/aws/server.sh deploy
   ```
6. Copy the reviews from the local database to the server (only into an empty database):
   ```bash
   bash deploy/aws/server.sh copy-data
   ```
7. Check it: `curl https://api.n09tal.me/ready` answers `{"status":"ready","database":"ok"}`.

A DNS server asked for the host name before the record existed remembers "no such name" for up to an hour.
Until then, `curl --resolve api.n09tal.me:443:<address> https://api.n09tal.me/ready` tests the server directly.

## Start and stop
```bash
bash deploy/aws/server.sh start    # waits until https://api.n09tal.me/health answers, about 1 to 2 minutes
bash deploy/aws/server.sh status   # whether the server runs and the API answers
bash deploy/aws/server.sh stop     # the data stays on the disk
```

To keep it on, do not stop it. The containers start again by themselves after a restart of the server.

## Update the backend
Commit the change, then push and deploy the new image:
```bash
bash deploy/aws/server.sh push
bash deploy/aws/server.sh deploy <tag>   # the short commit hash that push prints
```
`deploy` also runs new migrations. Without a tag it deploys the newest image in ECR. Changed settings
in `backend.env` or `server.env` take effect with the next `deploy` too.

## Change the domain
1. Add the A record of the new host name, as in step 4.
2. Change `API_DOMAIN` in `deploy/aws/server.env`.
3. `bash deploy/aws/server.sh deploy`. Caddy gets a certificate for the new name.
4. Change `NEXT_PUBLIC_API_BASE_URL` of the Vercel project and deploy the page again.

## Image scans
ECR scans each image when it is pushed (basic scanning, all repositories). The image `c186d2a` has two
critical and five high findings, all in Debian packages of the base image (`perl-base`, `util-linux`)
that the app does not use directly. Debian had no fixed version when it was pushed. Rebuilding with
`push` from a new commit picks up fixed packages once Debian ships them.

## Delete everything
```bash
bash deploy/aws/server.sh delete
```
This deletes the server, its database, the fixed address, the bucket and the settings in Parameter Store.
The images in ECR are kept.

## Notes
- This account may not use Systems Manager Run Command. `server.sh` runs its steps on the server through
  Session Manager sessions instead. A step runs in the background on the server, and short sessions check
  on it; a session that never reaches the server is ended and tried again.
- Docker Desktop on Windows keeps registry passwords in the Windows credential store, which cannot hold
  the long ECR password. `push` signs in with a throwaway Docker config that keeps it in a file instead,
  and deletes it afterwards.
