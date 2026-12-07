#!/usr/bin/env bash

# Reusable Git-to-Docker Compose release script (application service only).
#
# Requires: Bash, Git, Docker + Compose v2, curl, flock, Python 3, sudo Docker access.
#
# Usage: configure the environment variables below, then ./release.sh
#
# This script never runs database migrations or changes application data.
#
# This is the MANUAL path. For the automated path (GitHub Actions CI/CD +
# VPS controller with FAST / PROTECTED / BLOCKED classification, backup and
# migration rehearsal), see deploy/cd/ and docs/ADOPTING.md.

set -Eeuo pipefail


# CONFIGURATION. Set these in the shell or a non-committed wrapper; do not embed secrets.

REPO_DIR="${REPO_DIR:-/opt/my-app-source}"

COMPOSE_FILE="${COMPOSE_FILE:-compose.production.yml}"

SERVICE="${SERVICE:-app}"

CONTAINER="${CONTAINER:-my-app}"

IMAGE="${IMAGE:-my-app:latest}"

DOCKERFILE="${DOCKERFILE:-Dockerfile}"

BRANCH="${BRANCH:-main}"

HEALTH_URL="${HEALTH_URL:-https://example.com/health}"

HEALTH_PATTERN="${HEALTH_PATTERN:-}"   # Optional: literal body substring, e.g. '"status":"ok"'

# Optional: comma-separated JSON keys that must all equal "ok" in the health
# response, e.g. "status,database". When set, it is checked with Python and
# HEALTH_PATTERN is ignored. Same meaning as HEALTH_JSON_KEYS in config.
HEALTH_JSON_KEYS="${HEALTH_JSON_KEYS:-}"

DEPENDENCY_CONTAINER="${DEPENDENCY_CONTAINER:-}" # Optional: Redis container name, etc.

BACKUP_DIR="${BACKUP_DIR:-${HOME}/docker-release-backups}"

HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-180}"

ALLOW_SCHEMA_CHANGES="${ALLOW_SCHEMA_CHANGES:-0}" # Require an explicit separate review before using 1.

# Comma-separated schema path prefixes / file names that stop a release
# unless ALLOW_SCHEMA_CHANGES=1. Same meaning as SCHEMA_PATHS in config.
# Default matches the Prisma layout; change it for another migration tool.
SCHEMA_PATHS="${SCHEMA_PATHS:-prisma/,migrations/,schema.prisma,*.sql}"


log() { printf '[%s] %s\n' "$(date -u +'%Y-%m-%dT%H:%M:%SZ')" "$*"; }

fail() { log "ERROR: $*" >&2; return 1; }

need() { command -v "$1" >/dev/null 2>&1 || fail "Missing dependency: $1"; }

[[ "$(id -u)" -ne 0 ]] || { echo 'Run as a regular user with sudo Docker access, not root' >&2; exit 1; }

for x in git docker curl flock python3 sudo; do need "$x"; done

[[ "$HEALTH_URL" == https://* ]] || { echo 'Set HEALTH_URL to the production HTTPS health endpoint' >&2; exit 1; }

[[ -d "$REPO_DIR/.git" ]] || { echo "Git repo not found: $REPO_DIR" >&2; exit 1; }

cd "$REPO_DIR"

[[ -f "$COMPOSE_FILE" && -f "$DOCKERFILE" ]] || { echo 'Missing Compose file or Dockerfile' >&2; exit 1; }

mkdir -p "$BACKUP_DIR"

chmod 700 "$BACKUP_DIR"

exec 9>"$BACKUP_DIR/.release.lock"

flock -n 9 || { echo 'Another release is running' >&2; exit 1; }

sudo -v

sudo docker compose -f "$COMPOSE_FILE" config -q


# Verify Compose service uses exactly the target image (no silent wrong-service updates).

COMPOSE_IMAGE="$(sudo docker compose -f "$COMPOSE_FILE" config --format json | python3 -c 'import json,sys; d=json.load(sys.stdin);
print(d["services"][sys.argv[1]].get("image", ""))' "$SERVICE")"

[[ "$COMPOSE_IMAGE" == "$IMAGE" ]] || { echo "Compose service image '$COMPOSE_IMAGE' does not match configured IMAGE '$IMAGE'" >&2; exit 1; }

[[ "$(git symbolic-ref --quiet --short HEAD || true)" == "$BRANCH" ]] || { echo "Checkout must be on branch $BRANCH" >&2; exit 1; }

[[ -z "$(git status --porcelain --untracked-files=no)" ]] || { echo 'Tracked source changes detected. Stop and review.' >&2; exit 1; }


OLD_COMMIT="$(git rev-parse HEAD)"

OLD_IMAGE="$(sudo docker inspect "$CONTAINER" --format '{{.Image}}')"

[[ -n "$OLD_IMAGE" ]] || { echo 'Could not identify running image' >&2; exit 1; }

log "Fetch origin/$BRANCH"

git fetch origin "$BRANCH"

NEW_COMMIT="$(git rev-parse "origin/$BRANCH")"

git merge-base --is-ancestor "$OLD_COMMIT" "$NEW_COMMIT" || { echo 'Non-fast-forward change; manual review required' >&2; exit 1; }

if [[ "$NEW_COMMIT" == "$OLD_COMMIT" && "${FORCE_REDEPLOY:-0}" != 1 ]]; then

  log 'Already at latest commit; nothing to deploy (set FORCE_REDEPLOY=1 to rebuild)'

  exit 0

fi

log "Previous: ${OLD_COMMIT:0:12}; target: ${NEW_COMMIT:0:12}"

git diff --name-status "$OLD_COMMIT" "$NEW_COMMIT"

# Build a grep pattern from SCHEMA_PATHS (comma-separated). A path matches
# if it equals an entry, starts with an entry ending in "/", or matches a
# "*.sql"-style glob entry. Keep the default broad: any .sql file stops.
SCHEMA_PATTERN="$(python3 - "$SCHEMA_PATHS" <<'PY'
import sys, re
parts = []
for entry in sys.argv[1].split(','):
    entry = entry.strip()
    if not entry:
        continue
    if entry.startswith('*.'):
        parts.append(r'\.' + re.escape(entry[2:]) + r'$')
    elif entry.endswith('/'):
        parts.append(r'(^|/)' + re.escape(entry))
    else:
        parts.append(r'(^|/)' + re.escape(entry) + r'$')
print('|'.join(parts))
PY
)"

if [[ "$ALLOW_SCHEMA_CHANGES" != 1 ]] && git diff --name-only "$OLD_COMMIT" "$NEW_COMMIT" | grep -Eq "$SCHEMA_PATTERN";
then

  echo 'Database/schema/migration changes detected. Stop for a separate compatibility review.' >&2

  exit 1

fi

# Prevent Git from replacing a VPS-local Compose file with a newly tracked file.

if [[ -f "$COMPOSE_FILE" ]] && [[ -z "$(git ls-files -- "$COMPOSE_FILE")" ]] && git ls-tree -r --name-only "$NEW_COMMIT" | grep -Fxq "$COMPOSE_FILE"; then

  echo 'Incoming commit would replace the local Compose configuration. Stop.' >&2

  exit 1

fi

if [[ -n "$DEPENDENCY_CONTAINER" ]]; then

  DEP_STATE="$(sudo docker inspect "$DEPENDENCY_CONTAINER" --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}')"

  [[ "$DEP_STATE" == healthy || "$DEP_STATE" == running ]] || { echo "Dependency '$DEPENDENCY_CONTAINER' is $DEP_STATE" >&2; exit 1; }

fi



STAMP="$(date -u +'%Y%m%dT%H%M%SZ')-${NEW_COMMIT:0:8}"

RECORD="$BACKUP_DIR/$STAMP"

mkdir -m 700 "$RECORD"

ROLLBACK_TAG="${IMAGE%:*}:rollback-${STAMP}"

CANDIDATE_TAG="${IMAGE%:*}:candidate-${STAMP}"

printf '%s\n' "$OLD_COMMIT" > "$RECORD/old-commit"

printf '%s\n' "$NEW_COMMIT" > "$RECORD/new-commit"

printf '%s\n' "$OLD_IMAGE" > "$RECORD/old-image"

cp -p "$COMPOSE_FILE" "$RECORD/compose.snapshot.yml"

chmod 600 "$RECORD/compose.snapshot.yml"

sudo docker image tag "$OLD_IMAGE" "$ROLLBACK_TAG"

printf '%s\n' "$ROLLBACK_TAG" > "$RECORD/rollback-tag"

log "Saved rollback image $ROLLBACK_TAG"


# EXIT trap covers explicit failure/exit as well as failed commands.

PROMOTED=0

CUTOVER=0

FINISHED=0

recover() {

  local rc=$?

  trap - EXIT ERR INT TERM

  if (( rc != 0 && PROMOTED == 1 && FINISHED == 0 )); then

    log "FAILED (exit $rc); restoring previous image tag"

    if sudo docker image tag "$ROLLBACK_TAG" "$IMAGE"; then

      if (( CUTOVER == 1 )); then

        sudo docker compose -f "$COMPOSE_FILE" up -d --no-deps --no-build --force-recreate "$SERVICE" || log 'Rollback recreation failed; manual intervention required'

      fi

    else

      log 'Rollback image retag failed; manual intervention required'

    fi

    printf 'failed and rollback attempted\n' > "$RECORD/result"

  elif (( rc != 0 )); then

    printf 'failed before image promotion\n' > "$RECORD/result"

    log "FAILED (exit $rc); running container was not intentionally replaced"

  fi

  exit "$rc"

}

trap recover EXIT

trap 'exit 130' INT

trap 'exit 143' TERM


if [[ "$NEW_COMMIT" != "$OLD_COMMIT" ]]; then

  git merge --ff-only "origin/$BRANCH"

fi

[[ "$(git rev-parse HEAD)" == "$NEW_COMMIT" ]] || fail 'Checkout did not reach target commit'

log 'Building candidate image while existing application stays online'

sudo docker build --progress=plain -f "$DOCKERFILE" -t "$CANDIDATE_TAG" .

CANDIDATE_ID="$(sudo docker image inspect "$CANDIDATE_TAG" --format '{{.Id}}')"

printf '%s\n' "$CANDIDATE_ID" > "$RECORD/candidate-image"


log 'Promoting candidate and replacing the application container only'

PROMOTED=1

sudo docker image tag "$CANDIDATE_TAG" "$IMAGE"

CUTOVER=1

sudo docker compose -f "$COMPOSE_FILE" up -d --no-deps --no-build --force-recreate "$SERVICE"

RUNNING_IMAGE="$(sudo docker inspect "$CONTAINER" --format '{{.Image}}')"

[[ "$RUNNING_IMAGE" == "$CANDIDATE_ID" ]] || fail 'Running container uses the wrong image'


log "Waiting for application health (timeout ${HEALTH_TIMEOUT}s)"

DEADLINE=$((SECONDS + HEALTH_TIMEOUT))

while (( SECONDS < DEADLINE )); do

  STATE="$(sudo docker inspect "$CONTAINER" --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' 2>/dev/null || true)"

  [[ "$STATE" == healthy || "$STATE" == running ]] && break

  [[ "$STATE" == exited || "$STATE" == dead ]] && fail "Application exited: $STATE"

  sleep 5

done

[[ "$STATE" == healthy || "$STATE" == running ]] || fail "Container failed health timeout: $STATE"


log "Checking $HEALTH_URL"

PUBLIC_OK=0

for attempt in {1..12}; do

  if RESPONSE="$(curl -fsS --max-time 10 "$HEALTH_URL" 2>/dev/null)"; then

    if [[ -n "$HEALTH_JSON_KEYS" ]]; then

      if HEALTH_JSON_KEYS="$HEALTH_JSON_KEYS" RESPONSE="$RESPONSE" python3 -c 'import json,os,sys; keys=[k.strip() for k in os.environ["HEALTH_JSON_KEYS"].split(",") if k.strip()]; body=json.loads(os.environ["RESPONSE"]); sys.exit(0 if keys and all(body.get(k)=="ok" for k in keys) else 1)'; then

        PUBLIC_OK=1

        break

      fi

    elif [[ -z "$HEALTH_PATTERN" || "$RESPONSE" == *"$HEALTH_PATTERN"* ]]; then

      PUBLIC_OK=1

      break

    fi

  fi

  sleep 5

done

[[ "$PUBLIC_OK" == 1 ]] || fail 'Public health endpoint failed'

if [[ -n "$DEPENDENCY_CONTAINER" ]]; then

  DEP_STATE="$(sudo docker inspect "$DEPENDENCY_CONTAINER" --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}')"

  [[ "$DEP_STATE" == healthy || "$DEP_STATE" == running ]] || fail "Dependency became unavailable: $DEP_STATE"

fi

FINISHED=1

printf 'success\n' > "$RECORD/result"

log "SUCCESS: ${NEW_COMMIT:0:12}; rollback image $ROLLBACK_TAG"

log "Release record: $RECORD"

sudo docker ps --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}'
