# Git → Docker Compose release script

A configurable, **manual, one-command** application release for a single Docker Compose service. It fetches an approved branch, checks for unsafe repository conditions, saves a rollback image, builds a candidate, replaces only the named service, and verifies container/public health. It **does not** deploy databases, run migrations, restart unrelated dependencies, or verify GitHub Actions checks.

## Requirements

Ubuntu/Linux with Bash, Git, Docker Engine + Compose v2, Python 3, curl, flock, `sudo` access to Docker, and an existing Git clone using an authenticated remote. A Docker Compose file must already exist and its selected service must specify a fixed `image:` name. The image must be buildable by `docker build -f ... .` without Compose-only build arguments or secrets. A working production environment and proxy must already be configured.

## Configure for your application

Keep `release.sh` version-controlled; configure deployment-specific values in a **private launcher** on the server (not GitHub). Example:

```bash
#!/usr/bin/env bash
set -Eeuo pipefail
export REPO_DIR=/opt/my-app-source
export COMPOSE_FILE=compose.production.yml
export SERVICE=web
export CONTAINER=my-app
export IMAGE=my-app:latest
export DOCKERFILE=deploy/Dockerfile
export BRANCH=main
export HEALTH_URL=https://app.example.com/health
export HEALTH_PATTERN='"status":"ok"'
export DEPENDENCY_CONTAINER=my-redis  # optional; omit if unnecessary
exec bash "$REPO_DIR/release.sh"
```

Do not copy the example directly without adjusting all values. Never put secrets or `.env` values into the launcher or the repository. Install and syntax-check: `bash -n release.sh`; `chmod 700 /home/deploy/release-app`.

For an ordinary deployment, run `/home/deploy/release-app` after checking that the target branch has passed CI and received approval. When `main` hasn't changed, the script exits without rebuilding. Set `FORCE_REDEPLOY=1` to force a rebuild of the same commit.

## Safety design

- Exclusive filesystem lock prevents concurrent invocations.
- Refuses dirty tracked files and non-fast-forward history.
- Detects changes to `prisma/`, `migrations/`, SQL files; stops unless independently reviewed. **Never** assumes that unchanged schema files guarantee app/database compatibility.
- Refuses a change that would start tracking the VPS-local Compose file.
- Preserves the previous container image and a restricted Compose snapshot; does not snapshot database data or Docker volumes.
- Builds an isolated `:candidate-...` image before promoting `:latest`.
- Recreates only the selected application service with `--no-deps --no-build`.
- An EXIT handler attempts image rollback and container recreation after failure during promotion/cutover.
- Keeps the checked-out Git source at the new commit after image rollback; review before next release.
- **Not zero downtime:** replacing the container interrupts active requests briefly.
- No `prisma migrate`, `db push`, seed, reset, SQL mutation, `docker compose down`, or volume prune commands.

## Important limitations

- CI checks, approvals, release tags, and database backward compatibility must be verified outside the script.
- An HTTP health endpoint can return OK even if business workflows are broken. Perform read-only smoke tests after release.
- Rollback cannot undo database/data changes or guarantee compatibility with any irreversible external effects.
- The script relies on expected Docker image and container names matching Compose; inspect first.
- Docker images may contain sensitive build-time information; do not add secrets through Docker build arguments.
- If a custom Compose build needs additional contexts, args, or private registry access, adapt the candidate build step and test in staging.
- A failed rollback may require operator intervention. Release records reside in `${HOME}/docker-release-backups` by default.
- A private config launcher is required on a new VPS; it also needs Docker/Compose, Git credentials, TLS, production config, networks, and backups. Cloning this repo alone does not provision a new server.

## Manual recovery

Check `docker ps`, `docker logs`, and release record. Find the latest rollback tag in the release record, and if compatible:

```bash
sudo docker image tag my-app:rollback-YYYYMMDDTHHMMSS-abcd1234 my-app:latest
sudo docker compose -f compose.production.yml up -d --no-deps --no-build --force-recreate web
```

Replace example names and tag with actual release record values. Do not run the example unmodified.

## License

MIT. Review and test for your own infrastructure before use.
