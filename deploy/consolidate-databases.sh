#!/bin/bash
# Moves the data of the separate IPDR and CDR databases into schemas of the main database.
#
#   source database   its schema(s)           ->  target schema (in the main database)
#   ipdr              public                  ->  ipdr
#   cdr_d1            public, cdr_contract    ->  cdr_d1, cdr_contract
#   cdr_audit         public                  ->  cdr_audit
#   cdr_d3            cdr_d3                  ->  cdr_d3
#
# The source databases are only READ (pg_dump). They are not changed or dropped: they stay as a fallback until you
# drop them yourself, after checking the application on the single database.
#
# Run it with the application stopped (so nothing is written while it copies), on the database server's tools:
#   docker compose --profile app stop backend worker
#   docker compose exec -T db bash -s < deploy/consolidate-databases.sh              # copy + verify
#   DRY_RUN=1 docker compose exec -T -e DRY_RUN=1 db bash -s < deploy/consolidate-databases.sh   # only write the SQL
# or, from the backup service image (it has the client tools; set PGHOST/PGUSER/PGPASSWORD like backup.sh):
#   docker compose --profile backup run --rm backup bash /deploy/consolidate-databases.sh
#
# Safe to run again: a target schema that already holds tables is skipped, never overwritten.
# A copy runs in ONE transaction per source database: if anything fails, nothing of that database is loaded.
set -euo pipefail

: "${PGUSER:=${POSTGRES_USER:-caseuser}}"
export PGUSER
TARGET="${PGDATABASE:-${POSTGRES_DB:-casesdb}}"
unset PGDATABASE
export PGOPTIONS="${PGOPTIONS:-} -c client_min_messages=warning"
DRY_RUN="${DRY_RUN:-0}"
OUT="${CONSOLIDATE_DIR:-$(mktemp -d)}"
mkdir -p "$OUT"

IPDR_DB="${IPDR_DB_NAME:-ipdr}"
D1_DB="${CDR_DB_NAME_D1_SOURCE:-cdr_d1}"
AUDIT_DB="${CDR_DB_NAME_AUDIT_SOURCE:-cdr_audit}"
D3_DB="${CDR_DB_NAME_D3_SOURCE:-cdr_d3}"

q()   { psql --no-psqlrc -X -At -v ON_ERROR_STOP=1 "$@"; }
log() { printf '[consolidate] %s\n' "$*"; }

db_exists() { [ "$(q -d postgres -c "select 1 from pg_database where datname = '$1'")" = "1" ]; }
role_exists() { [ "$(q -d postgres -c "select 1 from pg_roles where rolname = '$1'")" = "1" ]; }
tables_in() { q -d "$TARGET" -c "select count(*) from pg_tables where schemaname = '$1'"; }

db_exists "$TARGET" || { echo "target database '$TARGET' does not exist" >&2; exit 1; }

# The extensions the moved schemas rely on. All live in the target's public schema (PostGIS: D3's code and column types
# say public.geography / public.ST_*; pg_trgm and btree_gist: the IPDR indexes).
if [ "$DRY_RUN" != "1" ]; then
    log "extensions in $TARGET.public: postgis, pg_trgm, btree_gist"
    q -d "$TARGET" -c "CREATE EXTENSION IF NOT EXISTS postgis" -c "CREATE EXTENSION IF NOT EXISTS pg_trgm" -c "CREATE EXTENSION IF NOT EXISTS btree_gist" >/dev/null
fi

# Rewrites one pg_dump (plain SQL) so that it loads into schema $DST of the target:
#   public.x  ->  $DST.x    (not inside COPY data, so no row is ever touched)
#   functions that pin "search_path = public"  ->  "$DST, public"
#   operator classes of the extensions stay public.* (they are installed there)
#   CREATE SCHEMA lines are dropped (the schemas are created below, with the right owner)
# With DST="-" (D3, already in its own schema) nothing is rewritten: its references to public.* are PostGIS's.
transform() {
    DST="$1" perl -ne '
        BEGIN { $s = $ENV{DST}; }
        if ($copy) { $copy = 0 if $_ eq "\\.\n"; print; next }
        $copy = 1 if /^COPY .* FROM stdin;$/;
        next if /^CREATE SCHEMA /;
        next if /^ALTER SCHEMA public OWNER TO /;   # the target schema keeps the owner given when it is created
        if ($s eq "-") { print; next }              # source is already in its own schema: only the lines above
        s/(?<![A-Za-z0-9_\$"])public\./$s./g;
        s/\b(ON|ALTER|IN) SCHEMA public\b/$1 SCHEMA $s/g;
        s/search_path TO \x27public\x27, \x27pg_temp\x27/search_path TO \x27$s\x27, \x27public\x27, \x27pg_temp\x27/g;
        s/search_path = public, pg_temp/search_path = $s, public, pg_temp/g;
        s/(?<![A-Za-z0-9_\$"])\Q$s\E\.(gin_trgm_ops|gist_trgm_ops|gist_[a-z0-9_]+_ops|gtrgm[a-z_]*)\b/public.$1/g;
        print;
    '
}

# relocate <source db> <target schema> <schema owner> <label> <pg_dump -n arguments...>
relocate() {
    local src="$1" dst="$2" owner="$3" label="$4"; shift 4
    db_exists "$src" || { log "$label: source database '$src' not found, skipped"; return 0; }
    if [ "$(tables_in "$dst")" != "0" ]; then
        log "$label: schema $TARGET.$dst already has tables, skipped (nothing is overwritten)"
        return 0
    fi
    local file="$OUT/$label.sql"
    log "$label: dumping $src and rewriting it for schema $dst"
    pg_dump --dbname="$src" --no-comments "$@" | transform "${REWRITE_AS:-$dst}" > "$file"
    if [ "$DRY_RUN" = "1" ]; then log "$label: DRY_RUN, wrote $file"; return 0; fi
    if role_exists "$owner"; then
        q -d "$TARGET" -c "CREATE SCHEMA IF NOT EXISTS \"$dst\" AUTHORIZATION \"$owner\""
    else
        q -d "$TARGET" -c "CREATE SCHEMA IF NOT EXISTS \"$dst\""
    fi
    log "$label: loading into $TARGET.$dst (one transaction)"
    psql --no-psqlrc -X -q -v ON_ERROR_STOP=1 --single-transaction -d "$TARGET" -f "$file" >/dev/null
}

# Pre-create the extra schema of D1 (the contract views) before its dump is loaded.
if db_exists "$D1_DB" && [ "$DRY_RUN" != "1" ] && [ "$(tables_in cdr_d1)" = "0" ]; then
    if role_exists cdr_it_migrator; then
        q -d "$TARGET" -c "CREATE SCHEMA IF NOT EXISTS cdr_contract AUTHORIZATION cdr_it_migrator"
    else
        q -d "$TARGET" -c "CREATE SCHEMA IF NOT EXISTS cdr_contract"
    fi
fi

relocate "$IPDR_DB"  ipdr      ipdr_owner      ipdr       -n public
relocate "$D1_DB"    cdr_d1    cdr_it_migrator cdr_d1     -n public -n cdr_contract
relocate "$AUDIT_DB" cdr_audit "$PGUSER"       cdr_audit  -n public
REWRITE_AS=- relocate "$D3_DB" cdr_d3 d3_owner cdr_d3 -n cdr_d3

[ "$DRY_RUN" = "1" ] && { log "dry run finished; review the files in $OUT"; exit 0; }

# Where each application's own login looks for its tables (a per-database setting of the role, no code change).
# ipdr: its schema first, then public (pg_trgm / btree_gist live there). D1 and the audit store: their schema only, so a
# missing table can never be answered by a same-named table of the case database. D3: as before, cdr_d3 then public (PostGIS).
log "role search_path settings and schema access in $TARGET"
q -d "$TARGET" <<SQL >/dev/null
DO \$\$
DECLARE r record;
BEGIN
  FOR r IN SELECT * FROM (VALUES
      ('ipdr_owner','ipdr, public'), ('ipdr_app','ipdr, public'),
      ('cdr_it_migrator','cdr_d1'),
      ('cdr_it_audit_w','cdr_audit'), ('cdr_it_audit_r','cdr_audit'),
      ('d3_owner','cdr_d3, public'), ('d3_app','cdr_d3, public')) AS v(role, path)
  LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r.role) THEN
      EXECUTE format('ALTER ROLE %I IN DATABASE %I SET search_path = %s', r.role, current_database(), r.path);
    END IF;
  END LOOP;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ipdr_app') AND EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'ipdr') THEN
    GRANT USAGE ON SCHEMA ipdr TO ipdr_app;
  END IF;
END \$\$;
SQL

# ---------------------------------------------------------------------------------------------- verification
# Every table of every source schema must exist in its target schema with exactly the same number of rows, and the
# Alembic version of each application must be unchanged.
log "verifying row counts (source -> target)"
bad=0
verify() { # <source db> <source schema> <target schema>
    local src="$1" ss="$2" ts="$3" t s n
    db_exists "$src" || return 0
    while IFS= read -r t; do
        s=$(q -d "$src" -c "select count(*) from \"$ss\".\"$t\"")
        if [ "$(q -d "$TARGET" -c "select to_regclass('\"$ts\".\"$t\"') is not null")" != "t" ]; then
            printf '  %-60s %9s %9s  MISSING\n' "$src.$ss.$t" "$s" "-"; bad=1; continue
        fi
        n=$(q -d "$TARGET" -c "select count(*) from \"$ts\".\"$t\"")
        if [ "$s" = "$n" ]; then mark=ok; else mark=MISMATCH; bad=1; fi
        printf '  %-60s %9s %9s  %s\n' "$src.$ss.$t -> $ts" "$s" "$n" "$mark"
    done < <(q -d "$src" -c "select tablename from pg_tables where schemaname = '$ss' order by 1")
}
verify "$IPDR_DB"  public    ipdr
verify "$D1_DB"    public    cdr_d1
verify "$AUDIT_DB" public    cdr_audit
verify "$D3_DB"    cdr_d3    cdr_d3

for pair in "$IPDR_DB:public:ipdr" "$D1_DB:public:cdr_d1" "$D3_DB:cdr_d3:cdr_d3"; do
    IFS=: read -r src ss ts <<<"$pair"
    db_exists "$src" || continue
    a=$(q -d "$src" -c "select string_agg(version_num, ',' order by version_num) from \"$ss\".alembic_version")
    b=$(q -d "$TARGET" -c "select string_agg(version_num, ',' order by version_num) from \"$ts\".alembic_version")
    [ "$a" = "$b" ] && echo "  alembic_version $ts: $b  ok" || { echo "  alembic_version $ts: source=$a target=$b  MISMATCH"; bad=1; }
done

if [ "$bad" != "0" ]; then log "VERIFICATION FAILED: see MISSING / MISMATCH above"; exit 1; fi
log "done: all rows copied and verified. The source databases are unchanged."
