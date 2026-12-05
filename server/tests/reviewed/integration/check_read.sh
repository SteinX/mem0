#!/bin/sh
set -eu
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
migration="$here/../../../migrations/reviewed"
bin=$(cd "$1" && pwd)
dir=$(mktemp -d /tmp/reviewed-store.XXXXXXXX)
trap '"$bin/pg_ctl" -D "$dir/db" -m fast -w stop >/dev/null 2>&1 || true' EXIT
unset PGHOST PGPORT PGDATABASE PGUSER PGSERVICE PGPASSWORD PGOPTIONS
"$bin/initdb" -D "$dir/db" -U fixture --encoding=UTF8 --no-locale >/dev/null
"$bin/pg_ctl" -D "$dir/db" -l "$dir/log" -o "-c listen_addresses='' -k $dir" -w start >/dev/null
export PGHOST="$dir" PGDATABASE=postgres PGUSER=fixture
sql() { "$bin/psql" -XqAt -v ON_ERROR_STOP=1 "$@"; }
test "$(sql -c "show server_version_num")" = 170006
sql <<'SQL'
CREATE EXTENSION vector VERSION '0.8.6';
CREATE ROLE reviewed_collection_service LOGIN;
CREATE ROLE reviewed_runtime;
CREATE ROLE core_ordinary LOGIN;
CREATE ROLE sidecar_shared LOGIN;
CREATE ROLE background_index LOGIN;
CREATE TABLE public.memories (id uuid PRIMARY KEY, vector vector(3), payload jsonb);
INSERT INTO public.memories VALUES(gen_random_uuid(),'[0,1,0]','{"data":"ordinary"}');
GRANT SELECT ON public.memories TO core_ordinary,sidecar_shared,background_index;
SQL
cluster=$(sql -c 'select system_identifier from pg_control_system()')
export POSTGRES_DB=postgres APP_DB_NAME=authfixture MEM0_REVIEWED_CLUSTER_ID="$cluster"
test "$("$2" "$migration/apply.py")" = applied
test "$("$2" "$migration/apply.py")" = verified
"$bin/createdb" authfixture
export HOME="$dir" MEM0_TELEMETRY=False
"$2" "$here/read_gate.py"
