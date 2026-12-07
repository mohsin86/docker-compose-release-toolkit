#!/usr/bin/env bash
# Read-only production backup. Explicit authorization required.
# Never migrates or restores over production.
#
# Usage: backup-live-readonly.sh SERVICE_FILE EXPECTED_DB_HOST APPROVE_READ_ONLY_PRODUCTION_BACKUP
#
# Configuration comes from the environment (see config/app.env.example):
#   BACKUP_SERVICE_NAME, DB_PORT, DB_NAME, DB_SSLMODE, PG_IMAGE,
#   RECORDS_DIR (default /opt/<APP_SLUG>/release-records), MIGRATION_TABLE.
set -Eeuo pipefail
umask 077
[[ $# == 3 && $3 == APPROVE_READ_ONLY_PRODUCTION_BACKUP ]] || { echo 'Usage: backup-live-readonly.sh SERVICE_FILE EXPECTED_DB_HOST APPROVE_READ_ONLY_PRODUCTION_BACKUP'; exit 1; }
service=$(realpath -e "$1"); host=$2
[[ -f $service && ! -L $1 && $(stat -c %a "$service") == 600 && $(stat -c %u "$service") == $(id -u) ]]
service_name="${BACKUP_SERVICE_NAME:-app_backup}"
db_port="${DB_PORT:-5432}"
db_name="${DB_NAME:-postgres}"
db_sslmode="${DB_SSLMODE:-verify-full}"
migration_table="${MIGRATION_TABLE:-public._prisma_migrations}"
pgimage="${PG_IMAGE:-postgres:17-alpine@sha256:f9cf3e1f0066f0eb0c48707d864f0ac5941e9ff454a072077d97a4d278d07d73}"
# Restrict libpq service configuration to a single explicit endpoint and TLS verification.
python3 - "$service" "$host" "$service_name" "$db_port" "$db_name" "$db_sslmode" <<'PY'
import configparser, sys, re
c = configparser.ConfigParser(interpolation=None, strict=True)
c.read(sys.argv[1])
name, host, port, dbname, sslmode = sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6]
assert c.sections() == [name] and not c.defaults()
s = c[name]
assert set(s) == {'host', 'port', 'dbname', 'user', 'password', 'sslmode'}
assert re.fullmatch(r'[A-Za-z0-9.-]+', host) and s['host'] == host and s['port'] == port and s['dbname'] == dbname and s['sslmode'] == sslmode and s['user'] and s['password']
PY
sudo -v
root="${RECORDS_DIR:-/opt/my-app/release-records}"; [[ -d $root && ! -L $root && $(stat -c %u:%a "$root") == 0:700 ]]
[[ $(id -u) == 0 ]]
record=$(mktemp -d "$root/live-backup-XXXXXXXX")
pg=(sudo -n docker run --rm --user "$(id -u):$(id -g)" --mount "type=bind,src=$service,dst=/run/pg_service.conf,readonly" -e PGSERVICEFILE=/run/pg_service.conf -e "PGSERVICE=$service_name" -e 'PGOPTIONS=-c default_transaction_read_only=on' -e PGCONNECT_TIMEOUT=10 -e PGSSLROOTCERT=system)
identity=$("${pg[@]}" --entrypoint psql "$pgimage" -X -qAt -w -v ON_ERROR_STOP=1 -c "SELECT current_database() || '|' || current_setting('transaction_read_only');")
[[ $identity == "$db_name|on" ]]
"${pg[@]}" --entrypoint psql "$pgimage" -X -qAt -w -v ON_ERROR_STOP=1 -c "SELECT json_build_object('database',current_database(),'captured_at',now(),'migrations',(SELECT json_agg(row_to_json(m) ORDER BY migration_name) FROM (SELECT migration_name,checksum,finished_at,rolled_back_at FROM $migration_table) m));" > "$record/history.json"
"${pg[@]}" --entrypoint pg_dump "$pgimage" -w --format=custom > "$record/database.dump.partial"
[[ -s $record/database.dump.partial ]]
sudo -n docker run --rm -i --network none --entrypoint pg_restore "$pgimage" --list < "$record/database.dump.partial" > "$record/toc.txt"
sudo -n docker run --rm -i --network none --entrypoint pg_restore "$pgimage" --file=/dev/null < "$record/database.dump.partial"
mv "$record/database.dump.partial" "$record/database.dump"
(cd "$record" && sha256sum database.dump > SHA256SUMS && sha256sum -c SHA256SUMS)
printf 'Backup archive readable: %s — full isolated restore still required\n' "$record"
