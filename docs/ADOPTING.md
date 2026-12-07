# Adopting the toolkit in a new project

Do the steps in order. Do not enable CD until step 5 says so.

## Step 1 — Copy + configure

Fork/clone this toolkit into your app repo (or vendor `deploy/cd/` into
it), then:

1. Copy `config/app.env.example` to a **private launcher on the VPS**
   (never in git) and fill in every variable: slug, registry, repo URL,
   paths, health URL, database host, migration table, poll/backup/retention,
   and `INITIAL_IMAGE_ID` (leave it empty until step 3 — it must be the
   live image id, reviewed).
2. Copy `config/config.example.json` to `config.json` and fill in the path
   lists: `schema_paths`, `safe_paths`, `reviewable_paths`,
   `excluded_paths`, `required_env_keys`, `required_mounts`, and `writers`.
   **List every process that can write to production Postgres** in
   `writers`, with `stop: true` and its compose service + container. If a
   writer cannot be stopped, set `stop: false` — migrations will stay
   BLOCKED until that changes, by design.
3. No project-specific values remain in code. Grep the code for your old
   project's slug, registry user, database host, and domain — every hit
   must be in `docs/examples/` only, never in `deploy/`, `config/`,
   `.github/`, or `release.sh`.

Secrets are **never** in these files or in git: the registry read-only
token (GHCR), the database password (in the backup service file, root
600), and the app env (in `ENV_FILE`, root 600).

## Step 2 — Wire CI + CD

1. Add `.github/workflows/ci.yml` — fill in `CI_INSTALL` / `CI_TEST` /
   `CI_LINT` / `CI_BUILD` for your stack. Node.js example shipped.
   For other stacks, replace the Node setup step too, and use these
   as a starting point — then test them locally first:

   | Stack | Install | Test | Lint / typecheck | Build |
   |---|---|---|---|---|
   | Node.js + Prisma (supported) | `npm ci` | `npm test` | `npx tsc --noEmit`, `npx eslint .` | `npm run build` |
   | Node.js, other ORM (Drizzle, TypeORM, Sequelize, Knex, Mongoose) | same CI as above | same | same | same — but CD with migrations will fail until you build a migration adapter, see Step 2.3 |
   | Python | `pip install -r requirements.txt` | `pytest` | `ruff check .` | — (or your build step) |
   | PHP | `composer install` | `vendor/bin/phpunit` | `vendor/bin/phpstan` | — (or your build step) |
   | Rust | `cargo fetch` | `cargo test` | `cargo clippy` | `cargo build --release` |
   | Go | `go mod download` | `go test ./...` | `go vet ./...` | `go build -o app .` |

   The CD gate tests in `deploy/cd/` (Python + Node) always run — they
   are the toolkit's own tests, not your app's. Do not remove them.
2. Replace `deploy/vps/Dockerfile.release` if you are not on Node.js —
   keep the `runner` + `migrator` targets and the manifest copy, and
   replace the base image / build / start commands with your stack's.
3. If you are not on Prisma / Postgres, implement a migration adapter
   first — see `docs/MIGRATION_ADAPTERS.md`. Do not enable CD until the
   adapter passes the disposable-rehearsal test.
4. Add `.github/workflows/release-images.yml` — set `REGISTRY` /
   `IMAGE_NAME` (defaults to your repo). Keep the GHCR package **private**;
   create a narrow read-only registry credential for the VPS only.
5. Push to `main` and confirm the first channel marker publishes with
   commit, sequence, and both digests. **Do not rename this workflow after
   the first publish** — the sequence (`github.run_number`) must keep
   increasing, or the controller blocks the channel as stale.

## Step 3 — Install observe-only

On the VPS as root, from a private directory (never from a shared /tmp):

1. Copy `deploy/cd/` to the VPS.
2. Run `APP_SLUG=<slug> bash deploy/cd/install-observe.sh`. It is
   fail-closed: if an installed file differs, it exits without changing
   anything. Do not delete installed files by hand.
3. Create the reviewed Compose candidate: run
   `docker compose config --format json` for the live stack, review it,
   and save it at `REVIEWED_COMPOSE_CANDIDATE` (VPS-local, never in git).
   Set `INITIAL_IMAGE_ID` to the live image id **after reviewing it**.
4. Run the controller once:
   `python3 /opt/<slug>/intelligent-cd/bin/controller.py --recheck`
   Expect a classification line (`FAST:` / `PROTECTED:` / `BLOCKED:`)
   followed by `OBSERVE ONLY: no backup, migration or activation performed.`
   Check `observed.json` and the record under the records dir.

## Step 4 — Rehearse + approve in observe mode

For any pending migration:

1. Review the SQL. Rehearse it on a disposable restore
   (`rehearse-migrations.sh`, or let the controller do it in PROTECTED
   mode after approvals).
2. Fill `deploy/cd/migration-approvals.json` in `main` with the exact
   SHA-256 + `classification` + `reviewed: true` +
   `rollbackCompatible: true` + `rollbackFrom: <live commit>`.
3. For restricted SQL, install `restricted-approval.json` on the VPS
   (root 600, never in git) — see `deploy/cd/restricted-approval.template.json`.
4. Confirm the single-writer boundary, then `--recheck` again — expect
   PROTECTED, still observe-only.

## Step 5 — Enable, one gate at a time, in a low-traffic window

These are separate, deliberate VPS-side decisions. None of them lives in git:

1. Scheduled read-only backups first: create
   `<CD_STATE_DIR>/scheduled-backup-enabled` (mode 600, root) containing
   exactly `ENABLE_SCHEDULED_READ_ONLY_BACKUPS`, then enable/start
   `<slug>-backup.timer`. Verify one scheduled backup before enabling CD.
2. Single-writer confirmation: create
   `<CD_STATE_DIR>/single-writer-confirmed` (mode 600) containing exactly
   the `SINGLE_WRITER_STATEMENT` from your config — only after confirming
   no other system writes to production.
3. Continuous deployment: create `<CD_STATE_DIR>/enabled` (mode 600)
   containing exactly `ENABLE_REVIEWED_CONTINUOUS_DEPLOYMENT`, then
   enable/start `<slug>-cd.timer`.

The controller then polls every `POLL_SECONDS`, classifies, and deploys —
or fails closed with `hold.json`.

Emergency stop: disable the two timers + remove the `enabled` file; read
the release record before clearing `hold.json`. See `docs/OPERATIONS.md`.
