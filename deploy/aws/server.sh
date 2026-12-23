#!/usr/bin/env bash
# Runs the demo on one EC2 server (deploy/aws/README.md). From the repository root, in Git Bash:
#   bash deploy/aws/server.sh <command>
#
#   init          write deploy/aws/server.env and backend.env with new passwords (both git-ignored)
#   push          build the backend image of the current commit and push it to ECR
#   create        create or update the AWS resources of deploy/aws/stack.yaml
#   deploy [TAG]  send the settings and start the containers; TAG defaults to the newest image in ECR
#   copy-data     copy the reviews from the local database to the empty one on the server
#   start | stop | status
#   check         show Docker, the swap and the containers on the server
#   delete        delete the server, its database and the other resources of the stack
set -euo pipefail
export MSYS_NO_PATHCONV=1  # Git Bash must not rewrite the /opt/... paths in the commands sent to the server
export AWS_PAGER=""
# The Session Manager plugin, in case this terminal was opened before it was installed.
if ! command -v session-manager-plugin > /dev/null && [ -d "/c/Program Files/Amazon/SessionManagerPlugin/bin" ]; then
  PATH="$PATH:/c/Program Files/Amazon/SessionManagerPlugin/bin"
fi

STACK=agentic-rag
REPO=agentic-rag-backend
HERE=deploy/aws
LOCAL_DB=agentic-rag-db  # the database container on the development computer

die() { echo "$*" >&2; exit 1; }

# A path Windows programs (aws, docker) understand; unchanged on Linux and macOS.
native_path() { if command -v cygpath > /dev/null; then cygpath -w "$1"; else echo "$1"; fi; }

setting() { grep -m1 "^$1=" "$2" | cut -d= -f2-; }

region() { aws configure get region || die "Set a region first: aws configure set region us-east-2"; }

registry() {
  local account r
  account=$(aws sts get-caller-identity --query Account --output text)
  r=$(region)
  echo "$account.dkr.ecr.$r.amazonaws.com"
}

stack_output() {
  aws cloudformation describe-stacks --stack-name "$STACK" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text
}

wait_for_agent() {
  local tries=0
  until [ "$(aws ssm describe-instance-information --filters "Key=InstanceIds,Values=$1" \
    --query "InstanceInformationList[0].PingStatus" --output text)" = Online ]; do
    tries=$((tries + 1))
    [ "$tries" -le 60 ] || die "The server did not connect to Session Manager within 5 minutes."
    sleep 5
  done
}

# Run a short bash script on the server as root through one Session Manager session (this account may not use
# Run Command) and print its output. A session now and then never reaches the server; then this gives up after
# a minute, ends the session and returns 1, so the caller can try again.
session() {
  local id=$1 encoded output session_id
  encoded=$(printf '%s\n' "$2" | base64 -w0)
  if output=$(timeout 60 aws ssm start-session --target "$id" --document-name AWS-StartNonInteractiveCommand \
    --parameters "{\"command\":[\"sudo bash -c 'echo $encoded | base64 -d | bash'\"]}" < /dev/null 2>&1 | tr -d '\r'); then
    sed -e '/^Starting session with SessionId/d' -e '/^Exiting session with sessionId/d' -e '/^[[:space:]]*$/d' <<< "$output"
    return 0
  fi
  session_id=$(sed -n 's/^Starting session with SessionId: //p' <<< "$output")
  [ -z "$session_id" ] || aws ssm terminate-session --session-id "$session_id" > /dev/null 2>&1 || true
  return 1
}

# Run a bash script on the server as root, print its output, fail if it fails. The script runs in the
# background on the server, so a lost session cannot stop it or run it twice; short sessions check on it.
run_on_server() {
  local id script run started=no tries=0 report
  id=$(stack_output InstanceId)
  wait_for_agent "$id"
  echo "On the server: $2" >&2
  run="$(date +%s)-$RANDOM"
  script=$(printf '%s\n' 'set -euo pipefail' 'export HOME=/root' \
    'until [ -f /var/lib/cloud/instance/boot-finished ]; do sleep 2; done' "$1" | base64 -w0)
  for _ in 1 2 3 4 5; do
    if session "$id" "mkdir -p /root/agentic-rag-runs && cd /root/agentic-rag-runs
if [ ! -e $run.sh ]; then
  echo $script | base64 -d > $run.sh
  setsid nohup bash -c 'bash $run.sh > $run.log 2>&1; echo \$? > $run.exit' > /dev/null 2>&1 < /dev/null &
fi" > /dev/null; then started=yes; break; fi
  done
  [ "$started" = yes ] || die "Could not reach the server through Session Manager."
  while [ "$tries" -lt 240 ]; do  # up to 20 minutes
    sleep 5
    tries=$((tries + 1))
    report=$(session "$id" "cd /root/agentic-rag-runs
if [ -e $run.exit ]; then cat $run.log; echo __EXIT__=\$(cat $run.exit); rm -f $run.*; else echo __RUNNING__; fi") || continue
    if grep -q '^__EXIT__=' <<< "$report"; then
      grep -v '^__EXIT__=' <<< "$report" || true
      grep -q '^__EXIT__=0$' <<< "$report" || die "The step on the server failed."
      return 0
    fi
  done
  die "The step on the server did not finish within 20 minutes."
}

init() {
  [ ! -e "$HERE/server.env" ] && [ ! -e "$HERE/backend.env" ] \
    || die "$HERE/server.env or backend.env exists already. Delete both to start over."
  local owner_password readonly_password session_password
  owner_password=$(openssl rand -hex 24)
  readonly_password=$(openssl rand -hex 24)
  session_password=$(openssl rand -hex 24)
  umask 077
  sed "s/<owner-password>/$owner_password/" "$HERE/server.env.example" > "$HERE/server.env"
  sed -e "s/<readonly-password>/$readonly_password/g" -e "s/<session-password>/$session_password/" \
    "$HERE/backend.env.example" > "$HERE/backend.env"
  echo "Wrote $HERE/server.env and $HERE/backend.env with new passwords."
  echo "Put the API key of the demo in GEMINI_API_KEY= of $HERE/backend.env."
}

push() {
  local tag reg
  [ -z "$(git status --porcelain -- backend db ingest pyproject.toml uv.lock deploy/Dockerfile .dockerignore)" ] \
    || die "Commit the backend changes first: the image is named after the commit."
  tag=$(git rev-parse --short HEAD)
  reg=$(registry)
  if aws ecr describe-images --repository-name "$REPO" --image-ids imageTag="$tag" > /dev/null 2>&1; then
    echo "$REPO:$tag is in ECR already."
    return
  fi
  # --provenance=false: one plain image, which ECR scans under its tag.
  docker build -f deploy/Dockerfile --platform linux/amd64 --provenance=false -t "$reg/$REPO:$tag" .
  # Docker Desktop keeps passwords in the Windows credential store, which cannot hold ECR's long ones.
  # A throwaway config with a placeholder entry makes Docker keep it in a file, deleted at the end.
  DOCKER_LOGIN_DIR=$(mktemp -d)
  trap 'rm -rf "${DOCKER_LOGIN_DIR:?}"' EXIT
  echo '{"auths":{"placeholder.invalid":{}}}' > "$DOCKER_LOGIN_DIR/config.json"
  aws ecr get-login-password \
    | docker --config "$(native_path "$DOCKER_LOGIN_DIR")" login --username AWS --password-stdin "$reg"
  docker --config "$(native_path "$DOCKER_LOGIN_DIR")" push "$reg/$REPO:$tag"
  echo "Pushed $REPO:$tag. Start it with: bash $HERE/server.sh deploy $tag"
}

create() {
  local vpc image
  vpc=$(aws ec2 describe-vpcs --filters Name=is-default,Values=true --query "Vpcs[0].VpcId" --output text)
  [ "$vpc" != None ] || die "This region has no default VPC."
  if aws cloudformation describe-stacks --stack-name "$STACK" > /dev/null 2>&1; then
    image=$(aws cloudformation describe-stacks --stack-name "$STACK" \
      --query "Stacks[0].Parameters[?ParameterKey=='ImageId'].ParameterValue" --output text)
  else
    image=$(aws ssm get-parameter --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64 \
      --query Parameter.Value --output text)
  fi
  aws cloudformation deploy --stack-name "$STACK" --template-file "$HERE/stack.yaml" \
    --capabilities CAPABILITY_IAM --parameter-overrides "VpcId=$vpc" "ImageId=$image" --no-fail-on-empty-changeset
  echo "Server address: $(stack_output PublicIp)"
}

deploy() {
  local tag reg bucket r
  [ -f "$HERE/server.env" ] && [ -f "$HERE/backend.env" ] || die "Run first: bash $HERE/server.sh init"
  [ -n "$(setting GEMINI_API_KEY "$HERE/backend.env")" ] \
    || die "Put the API key in GEMINI_API_KEY= of $HERE/backend.env first."
  tag=${1:-$(aws ecr describe-images --repository-name "$REPO" \
    --query "sort_by(imageDetails[?imageTags!=null], &imagePushedAt)[-1].imageTags[0]" --output text)}
  aws ecr describe-images --repository-name "$REPO" --image-ids imageTag="$tag" > /dev/null \
    || die "There is no image $REPO:$tag in ECR."
  reg=$(registry)
  bucket=$(stack_output TransferBucket)
  r=$(region)
  # The settings go to Parameter Store, encrypted; only this account and the server's role can read them.
  aws ssm put-parameter --name agentic-rag-server-env --type SecureString --overwrite \
    --value "file://$HERE/server.env" > /dev/null
  aws ssm put-parameter --name agentic-rag-backend-env --type SecureString --overwrite \
    --value "file://$HERE/backend.env" > /dev/null
  aws s3 cp "$HERE/compose.yaml" "s3://$bucket/config/compose.yaml" --only-show-errors
  aws s3 cp "$HERE/Caddyfile" "s3://$bucket/config/Caddyfile" --only-show-errors
  run_on_server "REGION=$r BUCKET=$bucket IMAGE=$reg/$REPO:$tag
$(cat << 'EOF'
mkdir -p /opt/agentic-rag
cd /opt/agentic-rag
umask 077
aws s3 cp "s3://$BUCKET/config/compose.yaml" compose.yaml --region "$REGION" --only-show-errors
aws s3 cp "s3://$BUCKET/config/Caddyfile" Caddyfile --region "$REGION" --only-show-errors
aws ssm get-parameter --region "$REGION" --name agentic-rag-server-env --with-decryption \
  --query Parameter.Value --output text > .env
echo "BACKEND_IMAGE=$IMAGE" >> .env
aws ssm get-parameter --region "$REGION" --name agentic-rag-backend-env --with-decryption \
  --query Parameter.Value --output text > backend.env
docker compose pull --quiet
docker compose up -d --wait --remove-orphans
# Migrations and logins need the owner account, which the running backend never gets.
set -a
. ./.env
set +a
owner="postgresql://rag:$POSTGRES_PASSWORD@db:5432/agentic_rag"
docker compose run --rm -T --no-deps -e DATABASE_URL="$owner" backend python -m db.migrate
docker compose run --rm -T --no-deps -e DATABASE_URL="$owner" backend python -m db.roles
docker compose ps --format "table {{.Service}}\t{{.Image}}\t{{.Status}}"
EOF
)" "deploy $tag"
}

copy_data() {
  local bucket count user db r
  bucket=$(stack_output TransferBucket)
  r=$(region)
  count=$(run_on_server 'cd /opt/agentic-rag && docker compose exec -T db psql -U rag -d agentic_rag -Atc "SELECT count(*) FROM reviews"' \
    "count reviews" | tr -d '[:space:]')
  [ "$count" = 0 ] || die "The server has $count reviews already; copy-data only fills an empty database."
  user=$(docker exec "$LOCAL_DB" printenv POSTGRES_USER)
  db=$(docker exec "$LOCAL_DB" printenv POSTGRES_DB)
  DUMP_DIR=$(mktemp -d)
  trap 'rm -rf "${DUMP_DIR:?}"' EXIT
  docker exec "$LOCAL_DB" pg_dump -U "$user" -d "$db" --data-only --format=custom \
    -t products -t reviews -t review_chunks -t review_aspects > "$DUMP_DIR/data.dump"
  aws s3 cp "$(native_path "$DUMP_DIR/data.dump")" "s3://$bucket/data.dump" --only-show-errors
  run_on_server "REGION=$r BUCKET=$bucket
$(cat << 'EOF'
cd /opt/agentic-rag
aws s3 cp "s3://$BUCKET/data.dump" /tmp/data.dump --region "$REGION" --only-show-errors
aws s3 rm "s3://$BUCKET/data.dump" --region "$REGION" --only-show-errors
docker compose exec -T db pg_restore -U rag -d agentic_rag --data-only --single-transaction < /tmp/data.dump
rm /tmp/data.dump
docker compose exec -T db psql -U rag -d agentic_rag -c ANALYZE -c "SELECT
  (SELECT count(*) FROM products) AS products, (SELECT count(*) FROM reviews) AS reviews,
  (SELECT count(*) FROM review_chunks) AS chunks, (SELECT count(*) FROM review_aspects) AS aspects"
EOF
)" "copy data"
}

health() { curl -fsS --max-time 5 "https://$1/health" > /dev/null 2>&1; }

start() {
  local id domain
  id=$(stack_output InstanceId)
  domain=$(setting API_DOMAIN "$HERE/server.env")
  aws ec2 start-instances --instance-ids "$id" > /dev/null
  echo "Starting the server..."
  aws ec2 wait instance-running --instance-ids "$id"
  echo "Waiting for https://$domain/health ..."
  for _ in $(seq 60); do
    if health "$domain"; then
      echo "The demo is up: https://$domain"
      return
    fi
    sleep 5
  done
  die "The server runs, but https://$domain/health does not answer yet. Check again with: bash $HERE/server.sh status"
}

stop() {
  local id
  id=$(stack_output InstanceId)
  aws ec2 stop-instances --instance-ids "$id" > /dev/null
  echo "Stopping the server..."
  aws ec2 wait instance-stopped --instance-ids "$id"
  echo "Stopped. While it is stopped only the disk and the fixed address cost money, about \$5 a month."
}

check() {
  run_on_server 'docker --version; docker compose version; swapon --show=NAME,SIZE --noheadings
cd /opt/agentic-rag 2> /dev/null && docker compose ps --format "table {{.Service}}\t{{.Image}}\t{{.Status}}" || echo "No containers yet."' "check"
}

status() {
  local id state domain
  id=$(stack_output InstanceId)
  state=$(aws ec2 describe-instances --instance-ids "$id" --query "Reservations[0].Instances[0].State.Name" --output text)
  echo "Server: $state"
  if [ "$state" = running ]; then
    domain=$(setting API_DOMAIN "$HERE/server.env")
    if health "$domain"; then echo "API: up at https://$domain"; else echo "API: https://$domain/health does not answer"; fi
  fi
}

delete() {
  local answer bucket
  read -r -p "This deletes the server and its database. Type the stack name ($STACK) to go on: " answer
  [ "$answer" = "$STACK" ] || die "Nothing was deleted."
  bucket=$(stack_output TransferBucket)
  aws s3 rm "s3://$bucket" --recursive --only-show-errors
  aws cloudformation delete-stack --stack-name "$STACK"
  echo "Deleting the stack, which takes a few minutes..."
  aws cloudformation wait stack-delete-complete --stack-name "$STACK"
  aws ssm delete-parameters --names agentic-rag-server-env agentic-rag-backend-env > /dev/null
  echo "Deleted. The images in ECR ($REPO) are kept; delete the repository too if you no longer need them."
}

[ -f "$HERE/stack.yaml" ] || die "Run this from the repository root."
case "${1:-}" in
  init) init ;;
  push) push ;;
  create) create ;;
  deploy) deploy "${2:-}" ;;
  copy-data) copy_data ;;
  start) start ;;
  stop) stop ;;
  status) status ;;
  check) check ;;
  delete) delete ;;
  *) sed -n '2,13p' "$0" >&2; exit 1 ;;
esac
