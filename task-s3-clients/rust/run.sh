#!/usr/bin/env bash
set -euo pipefail
rustc --version
export CARGO_BUILD_JOBS=3
export CARGO_HOME=/cache/registry CARGO_TARGET_DIR=/cache/target
cp -r /harness/rust /tmp/s3-rust
cd /tmp/s3-rust
if [[ ${1:-} == laravel ]]; then
  cd laravel
fi
cargo build --locked --bins
status=0
run() {
  printf '\n=== %s ===\n' "$*"
  if ! "$@"; then
    status=1
  fi
}
if [[ ${1:-} == laravel ]]; then
  for mode in default when_supported when_required; do
    if [[ $mode == default ]]; then
      run env S3_MODE="$mode" /cache/target/debug/s3-laravel
    else
      run env S3_MODE="$mode" AWS_REQUEST_CHECKSUM_CALCULATION="$mode" \
        AWS_RESPONSE_CHECKSUM_VALIDATION="$mode" /cache/target/debug/s3-laravel
    fi
  done
else
  for mode in default when_supported when_required crc64; do
    run /cache/target/debug/aws "$mode"
  done
  for mode in default crc64; do
    run /cache/target/debug/object_store "$mode"
  done
  run /cache/target/debug/loco
fi
exit "$status"
