# Database safety

## Expand-and-Contract

Ship a migration that only *adds* (new column/table, nullable or with a
default), deploy code that works with both the old and the new schema,
then in a later release remove what is no longer needed. Never ship a
migration that drops, renames, or rewrites data in the same release as
code that depends on the new shape. A migration that cannot be rolled
back by deploying the previous code is a migration that needs a human
recovery plan, not just an approval.

## Classification

Every release is classified before it deploys (see `classify.py` and the
README):

- **FAST** — no pending migrations, presentation-only or exactly reviewed
  application-only changes.
- **PROTECTED** — approved pending migrations or any other app /
  operational change. Backup + rehearsal first.
- **BLOCKED** — history conflict, schema change with no pending migration,
  or a pending migration without an exact approval.

An approval is exact: migration name, SHA-256 of the migration SQL,
`classification` (`compatible` | `restricted`), `reviewed: true`,
`rollbackCompatible: true`, and `rollbackFrom` equal to the currently
deployed commit. The controller re-hashes the SQL from the migrator image
itself — a hash in the approvals file that does not match the image blocks
the release.

## Rehearsal

For a PROTECTED release with pending migrations, the controller:

1. Stops every writer listed in config.
2. Takes a read-only backup of live (`backup-live-readonly.sh`), verified
   by SHA-256.
3. Restores it into a disposable database with no network access
   (`rehearse-migrations.sh`), runs the migrations there with the
   migrator image, and checks: before/after migration history matches
   live, all pending migrations applied, no blockers, and index/constraint
   integrity is clean.
4. Only then applies the migrations to live, re-checks history, and
   deploys.

A failed rehearsal blocks the deploy. A failed live migration is never
silently restored — read the release record first (see `docs/OPERATIONS.md`).

## Restricted SQL

SQL matching `DROP | TRUNCATE | DELETE | UPDATE | RENAME | ALTER COLUMN |
EXECUTE | DO | CREATE FUNCTION|TRIGGER|PROCEDURE` — or marked
`classification: restricted` in the approvals file — needs a second,
separate restricted approval on the VPS (`<CD_STATE_DIR>/restricted-approval.json`,
root, mode 600, never in git). It must match the exact release:
`{commit, previousImage, restricted: [[migration_name, sha256], …]}`.
The regex is deliberately broad: it will flag foreign-key
`ON DELETE RESTRICT` and `CREATE FUNCTION/TRIGGER` in otherwise safe
migrations. That is intentional — a human reads the SQL and decides.

## Single-writer boundary

Migrations require that only the listed writers can write to production
Postgres during the release. List **every** writer in config
(`writers`: service, container, `stop: true`). The controller stops all
of them before backup. If any writer has `stop: false`, migrations stay
BLOCKED. The operator confirms the boundary by creating the
single-writer file on the VPS with exactly the configured statement
(see `docs/ADOPTING.md` step 5). Do not create that file until you have
actually checked for external writers: cron jobs, workers, a second
service, a reporting tool, a manual `psql` session.

## What rollback cannot do

Rollback re-deploys the previous application image and health-checks it.
It cannot undo database/data changes or irreversible external effects
(emails sent, payments taken, courier bookings made). That is why
Expand-and-Contract, rehearsal, and the restricted-approval gate exist:
the safest rollback is a migration that never needed one.
