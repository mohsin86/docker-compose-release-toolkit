#!/usr/bin/env bash
# Restores a trusted snapshot into a fresh network-none database and
# rehearses the pending migrations there. No production access.
#
# Usage: rehearse-migrations.sh FULL_SHA MIGRATOR_IMAGE DUMP EXPECTED_DUMP_SHA256 RESTORE_LIST
#
# Configuration from the environment (see config/app.env.example):
#   IMAGE_REPO (required, e.g. ghcr.io/example/my-app), DB_NAME,
#   PG_IMAGE, MIGRATOR_COMMAND (default "migrate deploy"), RECORDS_DIR.
# The restore list is built by the controller; it already excludes the
# migration-tool extension entries (see MIGRATION_EXTENSION in config).
# There is deliberately no app-specific data check here: any check that
# reads a specific table or column belongs in the app, not in this toolkit.
set -Eeuo pipefail
umask 077
[[ $# == 5 ]] || { echo 'Usage: rehearse-migrations.sh FULL_SHA MIGRATOR_IMAGE DUMP EXPECTED_DUMP_SHA256 RESTORE_LIST'; exit 1; }
sha=$1; image=$2; dump=$(realpath -e "$3"); expected=$4; list=$(realpath -e "$5")
[[ -n "${IMAGE_REPO:-}" ]]
[[ $sha =~ ^[a-f0-9]{40}$ && $expected =~ ^[a-f0-9]{64}$ ]]
[[ "$image" == "$IMAGE_REPO@sha256:"* && "${image#*@sha256:}" =~ ^[a-f0-9]{64}$ ]]
[[ -f $dump && -f $list ]]
[[ $(sha256sum "$dump" | cut -d' ' -f1) == "$expected" ]]
here=$(cd -- "$(dirname -- "$0")" && pwd)
db_name="${DB_NAME:-postgres}"
pgimage="${PG_IMAGE:-postgres:17-alpine@sha256:f9cf3e1f0066f0eb0c48707d864f0ac5941e9ff454a072077d97a4d278d07d73}"
migrator_command="${MIGRATOR_COMMAND:-migrate deploy}"
root="${RECORDS_DIR:-/opt/my-app/release-records}"; [[ $(id -u) == 0 && -d $root && ! -L $root && $(stat -c %u:%a "$root") == 0:700 ]]
record=$(mktemp -d "$root/rehearsal-${sha:0:12}-XXXXXXXX")
secret=$(mktemp -d); chmod 700 "$secret"
created=0; db="rehearsal-${sha:0:12}-$RANDOM"
cleanup(){ local rc=$?; trap - EXIT; set +e; if ((created)); then sudo -n docker rm -f -v "$db" >/dev/null || echo 'Disposable container cleanup failed; inspect manually' >&2; fi; rm -rf -- "$secret"; exit "$rc"; }
trap cleanup EXIT
trap 'exit 130' INT; trap 'exit 143' TERM
sudo -v
sudo -n docker image inspect "$image" >/dev/null
[[ $(sudo -n docker image inspect "$image" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}') == "$sha" ]]
sudo -n docker run --rm --network none --entrypoint cat "$image" /app/release-manifest.json > "$record/manifest.json"
password=$(openssl rand -hex 16)
printf 'POSTGRES_PASSWORD=%s\nPOSTGRES_DB=%s\nPOSTGRES_USER=postgres\n' "$password" "$db_name" > "$secret/db.env"
printf 'DATABASE_URL=postgresql://postgres:%s@127.0.0.1:5432/%s?schema=public&sslmode=disable\n' "$password" "$db_name" > "$secret/migration.env"
unset password
sudo -n docker run -d --name "$db" --network none --env-file "$secret/db.env" --mount "type=bind,src=$dump,dst=/backup.dump,readonly" --mount "type=bind,src=$list,dst=/restore.list,readonly" "$pgimage" >/dev/null
created=1
for ((i=0;i<60;i++)); do
  if sudo -n docker exec "$db" pg_isready -h 127.0.0.1 -U postgres -d "$db_name" >/dev/null; then break; fi
  sleep 2
done
sudo -n docker exec "$db" pg_isready -h 127.0.0.1 -U postgres -d "$db_name"
sudo -n docker exec "$db" pg_restore -U postgres -d "$db_name" --exit-on-error --no-owner --no-privileges --use-list=/restore.list /backup.dump > "$record/restore.log" 2>&1
history(){ sudo -n docker exec "$db" psql -X -qAt -v ON_ERROR_STOP=1 -U postgres -d "$db_name" -c "SELECT json_build_object('database',current_database(),'captured_at',now(),'migrations',(SELECT json_agg(row_to_json(m) ORDER BY migration_name) FROM (SELECT migration_name,checksum,finished_at,rolled_back_at FROM ${MIGRATION_TABLE:-public._prisma_migrations}) m));"; }
# Mount only the two scripts and the specific private evidence directory.
check_history(){
  sudo -n docker run --rm --network none --user "$(id -u):$(id -g)" \
    --mount "type=bind,src=$here/check-image-history.mjs,dst=/gate/check-image-history.mjs,readonly" \
    --mount "type=bind,src=$here/migration-preflight.mjs,dst=/gate/migration-preflight.mjs,readonly" \
    --mount "type=bind,src=$record,dst=/evidence,readonly" \
    --entrypoint node "$image" /gate/check-image-history.mjs /evidence/manifest.json "/evidence/$1" "$sha" "$db_name"
}
history > "$record/before.json"
rc=0; check_history before.json > "$record/preflight.json" || rc=$?
[[ $rc == 0 || $rc == 2 ]]
if [[ $rc == 2 ]]; then
  # shellcheck disable=SC2086
  sudo -n docker run --rm --network "container:$db" --env-file "$secret/migration.env" "$image" $migrator_command > "$record/migrate.log" 2>&1
fi
history > "$record/after.json"
check_history after.json > "$record/postflight.json"
sudo -n docker exec "$db" psql -X -qAt -v ON_ERROR_STOP=1 -U postgres -d "$db_name" -c "SELECT count(*) FROM pg_index WHERE NOT indisvalid; SELECT count(*) FROM pg_constraint WHERE contype='f' AND NOT convalidated;" > "$record/integrity.txt"
[[ $(cat "$record/integrity.txt") == $'0\n0' ]]
echo SUCCESS > "$record/result.txt"
printf 'Migration rehearsal accepted: %s\n' "$record"
