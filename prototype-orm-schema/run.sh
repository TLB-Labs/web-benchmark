#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
root=$PWD
run="webbench-orm-$$"
db="$run-db"
network="$run-net"
scratch=$(mktemp -d)

cleanup() {
    local containers
    mapfile -t containers < <(docker ps -aq --filter "label=webbench.orm-prototype=$run")
    if ((${#containers[@]})); then
        docker rm -fv "${containers[@]}" >/dev/null
    fi
    docker network rm "$network" >/dev/null 2>&1 || true
    rm -rf -- "$scratch"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

docker network create --label "webbench.orm-prototype=$run" "$network" >/dev/null
docker run -d --name "$db" --network "$network" --network-alias postgres \
    --tmpfs /var/lib/postgresql:rw \
    --label "webbench.orm-prototype=$run" -e POSTGRES_PASSWORD=prototype postgres@sha256:64c8b0d31e4ab6ea665e8426ea406a94bf52de3c05b3a4a8bf713704eefa9328 >/dev/null
ready=false
for attempt in {1..60}; do
    if docker exec "$db" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; then
        ready=true
        break
    fi
    sleep 1
done
if [[ $ready != true ]]; then
    docker logs "$db"
    exit 1
fi

sql() {
    docker exec -i "$db" psql -X -v ON_ERROR_STOP=1 -U postgres -d "$1" "${@:2}"
}

create_database() {
    docker exec "$db" createdb -U postgres "$1" || return
    sql "$1" -q < schema.sql
}

snapshot() {
    docker exec "$db" pg_dump -U postgres --schema-only --no-owner --no-privileges \
        --exclude-table=public.migrations --exclude-table=public.migrations_id_seq \
        --exclude-table=public.doctrine_migration_versions \
        --exclude-table=public.django_migrations --exclude-table=public.django_migrations_id_seq \
        --exclude-table=public.alembic_version --exclude-table=public.seaql_migrations \
        --exclude-table=public.goose_db_version --exclude-table=public.goose_db_version_id_seq "$1" |
        sed '/^\\restrict /d; /^\\unrestrict /d; /^--/d; /^$/d'
}

entry() {
    local name=$1
    shift
    docker run --rm --network "$network" --label "webbench.orm-prototype=$run" \
        -e "DATABASE_URL=postgresql://postgres:prototype@postgres:5432/$name" \
        -e "PGDATABASE=$name" -e PGHOST=postgres -e PGUSER=postgres -e PGPASSWORD=prototype \
        -e PGOPTIONS='-c timezone=UTC' -e TZ=UTC "$@"
}

build() {
    local image=$1
    shift
    if ! docker build --progress=plain -t "$image" "$@" > "$scratch/build.log" 2>&1; then
        cat "$scratch/build.log"
        return 1
    fi
}

run_one() {
    local name=$1
    create_database "$name" || return
    sql "$name" -q < seed.sql || return
    snapshot "$name" > "$scratch/$name.before" || return
    sql "$name" -Atc "SELECT version(), current_setting('TimeZone')" || return
    local rc=0
    case "$name" in
        eloquent|doctrine)
            build webbench-orm-php php &&
                entry "$name" -v "$root/php:/prototype:ro" webbench-orm-php php "/prototype/$name.php" || rc=$?
            ;;
        django|sqlmodel)
            build webbench-orm-python -f python.Dockerfile . &&
                entry "$name" -e PYTHONDONTWRITEBYTECODE=1 -w /code -v "$root/$name:/code:ro" \
                    webbench-orm-python python run.py || rc=$?
            ;;
        laravel_rust)
            build webbench-orm-laravel-rust laravel-rust &&
                entry "$name" webbench-orm-laravel-rust || rc=$?
            ;;
        seaorm|gorm)
            local probe="${name}_probe"
            create_database "$probe" || return
            snapshot "$probe" > "$scratch/$probe.before" || return
            build "webbench-orm-$name" "$name" &&
                entry "$name" -e "DRIFT_DATABASE_URL=postgresql://postgres:prototype@postgres:5432/$probe" \
                    "webbench-orm-$name" || rc=$?
            snapshot "$probe" > "$scratch/$probe.after" || return
            echo "$name drift probe database delta"
            if ((rc != 0)); then
                echo 'Entry failed. Consult its output to see whether the drift probe ran.'
            fi
            if diff -u --label before --label after "$scratch/$probe.before" "$scratch/$probe.after"; then
                echo 'No DDL changes to the probe database'
            fi
            ;;
        *) echo "Unknown entry $name" >&2; return 1 ;;
    esac

    snapshot "$name" > "$scratch/$name.after" || return
    if diff -u --label canonical-before --label canonical-after "$scratch/$name.before" "$scratch/$name.after"; then
        echo 'PASS canonical pg_dump unchanged'
    else
        echo 'FAIL canonical pg_dump changed'
        rc=1
    fi
    echo 'Public tables'
    sql "$name" -Atc "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename" || return
    if ((rc == 0)); then
        sql "$name" < verify.sql || return
    fi
    return "$rc"
}

if (($# == 0)); then
    set -- eloquent doctrine django sqlmodel gorm seaorm laravel_rust
fi
status=0
for name; do
    echo "Running $name"
    set +e
    run_one "$name" 2>&1 | tee "logs/$name.log"
    result=${PIPESTATUS[0]}
    set -e
    if ((result != 0)); then
        echo "FAIL $name (exit $result)" | tee -a "logs/$name.log"
        status=1
    else
        echo "PASS $name mapping and canonical schema" | tee -a "logs/$name.log"
    fi
done
exit "$status"
