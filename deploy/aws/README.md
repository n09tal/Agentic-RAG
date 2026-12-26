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
| [`github-trust.json`](github-trust.json), [`github-policy.json`](github-policy.json) | Who may use the role GitHub Actions deploys with, and what it may do |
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
A merge into `main` deploys itself ([Automatic deploys](#automatic-deploys)). By hand, from a commit:
```bash
bash deploy/aws/server.sh push
bash deploy/aws/server.sh deploy <tag>   # the short commit hash that push prints
```
`deploy` also runs new migrations. Without a tag it deploys the newest image in ECR. Changed settings
in `backend.env` or `server.env` take effect only with a `deploy` from this computer: GitHub Actions
never sees these files.

## Automatic deploys
Every push to `main` runs [`ci.yml`](../../.github/workflows/ci.yml). When the backend tests and the frontend
build pass, it calls [`deploy.yml`](../../.github/workflows/deploy.yml), which runs the same `server.sh` as above:

1. `push` builds the image and tags it with the commit, for example `c186d2a`. Tags in ECR cannot be
   overwritten, so a tag always means the same image.
2. `release <tag>` deploys it. A stopped server is started for the deploy and stopped again afterwards,
   also when the deploy fails; a running server stays on.
3. The run ends when `https://<API_DOMAIN>/health` answers. The table of containers in its log shows the
   image that runs.

A failing test stops the run before step 1, and nothing changes on the server. Pull requests run the
tests but never deploy. Vercel builds the web page by itself on every push to `main`.

For `08c8e01` the whole run took about three and a half minutes: a minute of tests, half a minute to build and
push the image, a minute and a half to start the server, deploy, check and stop it again.

**No AWS keys are stored in GitHub.** Each run gets a token from GitHub, and AWS exchanges it for
credentials that last at most an hour (OpenID Connect). The role `agentic-rag-github-deploy` trusts only
runs on the `main` branch of this repository ([`github-trust.json`](github-trust.json)). GitHub names the
repository in its tokens with the ids of the owner and the repository (`repo:owner@id/name@id:ref:...`), which
`server.sh github` reads from GitHub; a new repository that takes over the name later is not trusted.

The role may push images, start and stop this one server and send it the deploy script
([`github-policy.json`](github-policy.json)); it can neither read nor change the settings in Parameter Store.

### Set it up once
1. Create the role. It prints the role's ARN; running it again updates the role.
   ```bash
   bash deploy/aws/server.sh github
   ```
   It uses IAM calls rather than CloudFormation, because CloudFormation may not create IAM resources with
   the credentials of `aws login`.
2. In the GitHub repository, under Settings, Secrets and variables, Actions, Variables, add:

   | Variable | Value |
   |---|---|
   | `AWS_ROLE_ARN` | the ARN from step 1 |
   | `AWS_REGION` | `us-east-2` |
   | `API_DOMAIN` | `api.n09tal.me` |

   None of these is a secret, so they are variables, not secrets.

### Roll back
Run the Deploy workflow by hand with the tag of an earlier image: in the repository, Actions, Deploy,
Run workflow, branch `main`, then the tag. It deploys that image without building anything. The earlier
tags are the image tags in ECR, or the commit ids of `main`.

The migrations so far only add tables, columns, indexes and roles and never drop or rename anything, so an
older image still works with the newer database. A migration that removes something would have to wait until
no image in use needs it.

Tried on 2026-12-26 with the server stopped: a deploy of the previous image `f3b3def`, then back to `08c8e01`.
Both runs skipped the build, started the server, deployed, passed the health check and stopped the server
again, in about a minute and a half each.

### Check a release
The tests run against a local database with a fake language model. After a deploy that changes the agent,
ask these on the live page ([questions](../../evals/questions/demo-v1.json)), about 20 Gemini requests:

| Ask | Expect |
|---|---|
| q21 Is battery life a common complaint for the Sony WH-1000XM5? Give the numbers. | a rate with its denominator |
| then: What about the Sennheiser Momentum 4? | the same question for the other product |
| q31 Which of the two, the Sony WH-1000XM5 or the Sennheiser Momentum 4, has fewer battery complaints? | both rates and a conclusion |
| q33 Is the Sony comfortable? | buttons to choose a model; a second click on one says it was already handled |
| q43 Does the heart rate sensor of the Sennheiser Momentum 4 work well? | the reviews do not answer this |

Open one cited review to see the quote in the original text. These are asked by hand rather than after
every deploy, because each one spends the demo's model quota and the answers are not word for word the
same each time.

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
This deletes the server, its database, the fixed address, the bucket, the settings in Parameter Store and
the role of GitHub Actions.
The images in ECR are kept.

## Notes
- This account may not use Systems Manager Run Command. `server.sh` runs its steps on the server through
  Session Manager sessions instead. A step runs in the background on the server, and short sessions check
  on it; a session that never reaches the server is ended and tried again.
- Docker Desktop on Windows keeps registry passwords in the Windows credential store, which cannot hold
  the long ECR password. `push` signs in with a throwaway Docker config that keeps it in a file instead,
  and deletes it afterwards.
