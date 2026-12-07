# Migration adapter interface

v2.0 ships one adapter: **Prisma** (Postgres). That means Node.js +
Prisma + Postgres is the only stack with working CD + migrations.
A Node.js app with Drizzle, TypeORM, Sequelize, Knex, Mongoose /
MongoDB, MySQL, or plain SQL does **not** work with CD today — it
needs an adapter, just like Python / PHP / Rust / Go. A future adapter
(Flyway, Alembic, Drizzle, TypeORM, a custom SQL runner, or `none` for
apps with no database) must satisfy this contract before it can be used by the
controller, the rehearsal script, and the manifest generator. Do not
claim an adapter works until all five parts are implemented and tested
with the disposable-rehearsal flow.

## 1. Migration files

- Migrations live under `MIGRATION_DIR` (default `prisma/migrations`),
  one directory per migration, named `<sortable-prefix>_<name>/`,
  containing one `migration.sql` file.
- `committedManifest()` in `migration-preflight.mjs` hashes each
  `migration.sql` from committed git history (never the working tree)
  and returns `{commit, migrations: Map<name, sha256>}`.
- An adapter with a different layout must provide its own
  `committedManifest()` that returns the same shape, and set
  `MIGRATION_DIR` to its directory.

## 2. Migration history table

- The live database must expose a history table the controller can read
  with a single read-only query returning, per applied migration:
  `migration_name`, `checksum` (SHA-256 hex of the migration SQL),
  `finished_at` (timestamp or null), `rolled_back_at` (timestamp or null).
- `MIGRATION_TABLE` names it (default `public._prisma_migrations`).
- `assess()` in `migration-preflight.mjs` compares that history against
  the manifest: unknown / unfinished / rolled-back / duplicate / checksum
  mismatch entries are blockers; manifest entries absent from history are
  `pending`. An adapter whose history table has different columns must
  provide its own `assess()` with the same return shape
  (`{pending, blockers, exitCode, …}`).

## 3. Migrator image

- The migrator image is built from `deploy/vps/Dockerfile.release`
  (`migrator` target). It must:
  - contain the migration files at `/app/<MIGRATION_DIR>/`,
  - contain `/app/release-manifest.json` (same bytes as the runner),
  - accept `MIGRATOR_COMMAND` (default `migrate deploy`) as its
    entrypoint arguments and apply pending migrations using
    `DATABASE_URL` from its environment,
  - exit non-zero on any migration failure, and never start the app.
- The controller runs the migrator with `--network none` for history
  checks, and with the disposable database network for rehearsal.

## 4. Rehearsal

- `rehearse-migrations.sh` restores a backup into a disposable Postgres
  container, runs the migrator command there, and checks history before
  and after. An adapter must work in that flow: no production access, no
  network, no app-specific data checks inside the rehearsal script.
- If the adapter's database is not Postgres, the backup/restore steps
  (`backup-live-readonly.sh`, `rehearse-migrations.sh`, `PG_IMAGE`) must
  be replaced as a unit — do not mix a Postgres backup with a non-Postgres
  migrator.

## 5. Classification

- `classify.py` treats any change under `SCHEMA_PATHS` with no pending
  migration as BLOCKED, and any pending migration without an exact
  approval as BLOCKED. An adapter sets `SCHEMA_PATHS` to its own schema
  locations (e.g. `db/migrations/` for Flyway, `alembic/versions/` for
  Alembic) in `config.json`.
- Restricted-SQL detection (`RESTRICTED_SQL` in `controller.py`) is
  SQL-shaped. A non-SQL adapter must define its own restricted-operation
  list and its own restricted-approval check.

## What is NOT an adapter

- Caching, queueing, or app-specific data checks (for example counting
  encrypted credentials in a specific table) are **not** part of the
  adapter interface and must not be added to the generic scripts. The
  v2 controller deliberately has no app-specific data check.
- `MIGRATION_TOOL=none` is not implemented in v2.0. An app with no
  database should use the manual `release.sh` path, or implement the
  `none` adapter (history table always empty, migrator is a no-op image)
  and prove it with the rehearsal tests before enabling CD.
