#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
export COMPOSE_PROJECT_NAME="webbench-s3-27-$$"
export S3_RUN=replay
log_dir=$(mktemp -d "${TMPDIR:-/tmp}/webbench-s3-27.XXXXXX")
printf 'Writing logs to %s\n' "$log_dir"

cleanup() {
  local result=$?
  docker compose logs --no-color --no-log-prefix wire > "$log_dir/wire.jsonl" 2>&1 || true
  docker compose logs --no-color --no-log-prefix rustfs > "$log_dir/rustfs.log" 2>&1 || true
  docker compose down --volumes --remove-orphans > "$log_dir/cleanup.log" 2>&1 || result=1
  exit "$result"
}

trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

docker compose up -d rustfs wire
docker compose run --rm --no-deps setup > "$log_dir/setup.log" 2>&1
docker compose exec -T rustfs /usr/bin/rustfs --version > "$log_dir/rustfs-build.log"
status=0
for service in php rust laravel go python; do
  if docker compose run --rm --no-deps "$service" > "$log_dir/$service.log" 2>&1; then
    printf '%s finished with status 0\n' "$service"
  else
    printf '%s finished with status %s\n' "$service" "$?"
    status=1
  fi
done
exit "$status"
