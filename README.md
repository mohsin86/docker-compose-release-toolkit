# Git → Docker Compose release toolkit

A reusable **GitHub Actions + VPS controller** pipeline for Docker Compose
apps, plus the original manual `release.sh` as the emergency path.

Push to `main` → CI checks → CD builds runner + migrator images by digest
and publishes a production-channel marker → a pull controller on the VPS
classifies the release and deploys it, with backup, rehearsal, and rollback
built in.

## Supported stacks

**Node.js + Prisma + Postgres — full support in v2.0.** That is the
only stack where CI + CD + migrations all work out of the box. A Node.js
app with Prisma works — fill in your config and go.

**Node.js without Prisma — CD will break, and I was wrong to say
"Node.js works".** Most Node apps do not use Prisma — they use Drizzle,
TypeORM, Sequelize, Knex, Mongoose / MongoDB, MySQL, or plain SQL.
For those, the CD pipeline fails today, because:

- `create-release-manifest.mjs` throws `No committed migrations found
  in prisma/migrations` if there is no `prisma/migrations/` folder,
  and the release workflow also fails if the manifest has 0 migrations.
- The `migrator` image in `Dockerfile.release` copies `prisma/` and
  `prisma.config.ts` and runs `prisma migrate deploy` — it will not
  build / run for another ORM.
- The controller expects the `_prisma_migrations` history table.

What still works for a non-Prisma Node app: CI (tests, build) and the
manual `release.sh` path, which just builds your own Dockerfile.
What does **not** work yet: automatic CD with migrations. To fix it,
implement a migration adapter for your ORM — see
`docs/MIGRATION_ADAPTERS.md` — and do not enable CD until it passes
the disposable-rehearsal test.

**Python, PHP, Rust, Go — same as non-Prisma Node: possible, not out
of the box.** The controller, classification, backup, health check, and
FAST / PROTECTED / BLOCKED logic are language-free — they only pull
Docker images and run Docker Compose. But you must adapt 3 things
first (see `docs/ADOPTING.md`, Step 2, and `docs/MIGRATION_ADAPTERS.md`):

1. **CI** — replace the Node commands in `ci.yml` with your stack's
   install / test / lint / build commands.
2. **Dockerfile** — replace `deploy/vps/Dockerfile.release` with your
   stack's base image and build / start commands. Keep the two targets
   (`runner` + `migrator`) and copy `release-manifest.json` into both.
3. **Migrations** — implement a migration adapter for your tool
   (Alembic, Flyway / Laravel, sqlx / diesel, golang-migrate, or `none`
   for no database). Do not enable CD until the adapter passes the
   disposable-rehearsal test.

If your app has no database, use the manual `release.sh` path for now —
the `none` adapter is not built yet.

## What it is

| Piece | What it does |
|---|---|
| `release.sh` | Manual, one-command application release (v1). Fetches an approved branch, saves a rollback image, builds a candidate, replaces only the named service, verifies health. Never runs migrations. |
| `.github/workflows/ci.yml` | CI template: install, tests, typecheck, lint, production build, plus the CD gate tests. |
| `.github/workflows/release-images.yml` | CD: builds runner + migrator by digest, publishes to GHCR, publishes the production-channel marker. Push to `main` only. |
| `deploy/cd/controller.py` | VPS pull controller (root, observe-only by default). Polls the channel, classifies FAST / PROTECTED / BLOCKED, deploys or fails closed. |
| `deploy/cd/classify.py` | The classification rules, config-driven. |
| `deploy/cd/backup-live-readonly.sh` | Read-only production backup, verified by hash. |
| `deploy/cd/rehearse-migrations.sh` | Restores the backup into a disposable database and rehearses migrations there. |
| `deploy/cd/migration-preflight.mjs` + `check-image-history.mjs` | Read-only migration-history gates (Node). |

## Requirements

Ubuntu/Linux with Bash, Git, Docker Engine + Compose v2, Python 3, Node 22,
curl, flock, `sudo` access to Docker, and an existing Git clone using an
authenticated remote. A Docker Compose file must already exist and its
selected service must specify a fixed `image:` name. A working production
environment and proxy must already be configured. Cloning this repo alone
does not provision a server.

v2.0 scope: **Node.js + Prisma + Postgres + GHCR only, full support.**
Docker Hub and non-Prisma migration tools are not implemented; see
`docs/MIGRATION_ADAPTERS.md` for the adapter interface a future adapter
must satisfy. For Python / PHP / Rust / Go, see "Supported stacks" above.

## Quick start

1. Read `docs/ADOPTING.md` — the 5-step adoption guide. Do not skip it.
2. Copy `config/app.env.example` to a private VPS launcher and
   `config/config.example.json` to your `config.json`. Fill in every value.
   No secrets in either file, ever.
3. Add the two workflows, fill in your CI commands, push to `main`, and
   confirm the first channel marker publishes.
4. Install the controller observe-only, rehearse, approve, then enable one
   gate at a time in a low-traffic window.

## Continuous Integration (CI)

Every push to `main` runs the project's own checks before anything can
publish: dependency install, automated tests, TypeScript validation, ESLint
checks, and production build verification. The workflow is a template —
the commands come from config, so a Next.js project, a plain Node project,
or a Docker-only project each fill in their own steps. If CI fails,
nothing is published and nothing on the VPS changes.

## Continuous Deployment (CD)

After CI passes, the release workflow builds two images from the same
commit — a runner (the app) and a migrator (database tooling) — labels them
with the exact commit and repo source, publishes both by immutable digest
to GHCR, and publishes a channel marker containing
`{commit, runner, migrator, sequence}` where `sequence` is the workflow run
number. The VPS controller polls that marker (default every 60 seconds),
pulls both images by digest, verifies the labels and the release manifest,
and only then decides what to do. **Do not rename the release workflow
after the first publish** — the sequence must keep increasing.

## Database safety — Expand-and-Contract + rehearsal

Database changes are the dangerous part, so they are never deployed on
trust. First, follow Expand-and-Contract: ship a migration that only
*adds* (new column/table, nullable or with a default), deploy code that
works with both the old and the new schema, then in a later release remove
what is no longer needed. Never ship a migration that drops, renames, or
rewrites data in the same release as code that depends on the new shape.
Second, every release is classified before it deploys (below). Third, for
any release with pending migrations, the controller takes a read-only
backup of live, restores it into a disposable database with no network
access, runs the migrations there, and only proceeds if the rehearsal's
before/after migration history, integrity checks, and pending list all
match. A failed rehearsal blocks the deploy; a failed live migration is
never silently restored — read the release record first.
See `docs/DATABASE_SAFETY.md`.

## FAST / PROTECTED / BLOCKED

- **FAST** — No pending migrations and only presentation-only changes, or
  application-only code changes that exactly match the reviewed
  `application-review.json` for that commit: deploy directly, no backup.
- **PROTECTED** — Any other app/operational change, or approved pending
  migrations: stop the app writers, take a read-only backup, rehearse the
  migrations on a disposable copy, apply them, then deploy.
- **BLOCKED** — Migration history conflict, schema files changed with no
  pending migration, or a pending migration without an exact approval
  (matching name, SHA-256, classification, and `reviewed: true`): no
  deploy, no backup, no migration. The release is recorded as observed so
  a human can see the exact reason.

Restricted SQL (`DROP` / `TRUNCATE` / `DELETE` / `UPDATE` / `RENAME` /
`ALTER COLUMN` / `EXECUTE` / `DO` / `CREATE FUNCTION|TRIGGER|PROCEDURE`)
needs a second, separate restricted approval on the VPS (root, mode 600,
never in git), plus a confirmed single-writer boundary — only the listed
writers may write to production during a migration release. If any listed
writer cannot be stopped, migrations stay BLOCKED.

## Rollback

The previous image is always preserved as a rollback tag and the previous
Compose overlay is saved in the release record. A FAST failure, a
pre-migration failure, or a fully-applied migration with a reviewed
rollback is rolled back at the application level and health-checked. A
failed migration is *not* automatically restored from backup — that needs
a human decision, because new data may have been written after the
migration. The controller writes `hold.json` and stops deploying until a
human reads the record and clears it. Rollback cannot undo database/data
changes or irreversible external effects.

## Manual path (`release.sh`)

`release.sh` stays as the emergency manual path — e.g. to deploy a fix the
controller itself blocks. It fetches an approved branch, refuses dirty /
non-fast-forward history, stops on schema changes unless
`ALLOW_SCHEMA_CHANGES=1`, saves a rollback image + Compose snapshot,
builds a `:candidate-…` image, promotes it, recreates only the named
service, and health-checks. It does **not** deploy databases, run
migrations, restart unrelated dependencies, or verify GitHub Actions
checks. See the "Configure for your application" section in the v1 README
history; the launcher example now lives in `config/app.env.example`.

## Limitations (honest)

- Not zero downtime — replacing the container interrupts active requests briefly.
- A passing health endpoint does not prove business workflows work — run read-only smoke tests after release.
- The controller checks the app's identity, environment, storage, and health, but it cannot know your app's business rules.
- Backups are on-VPS release records by default — add offsite backup separately if you need it.
- The manual `release.sh` still cannot deploy databases or run migrations.
- Cloning this repo alone does not provision a server — Docker, Git credentials, TLS, production config, networks, and backups must already exist.

## Manual recovery

Check `docker ps`, `docker logs`, and the release record. Find the latest
rollback tag in the release record, and if compatible:

```bash
sudo docker image tag my-app:rollback-YYYYMMDDTHHMMSS-abcd1234 my-app:latest
sudo docker compose -f compose.production.yml up -d --no-deps --no-build --force-recreate web
```

Replace example names and tag with actual release record values. Do not
run the example unmodified. See `docs/OPERATIONS.md` for hold / emergency
stop.

## License

MIT. Review and test for your own infrastructure before use.
