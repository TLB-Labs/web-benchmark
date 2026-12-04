#!/bin/sh
# Run in the directory containing the downloaded, unrenamed release assets.
set -eu
if [ "$#" -ne 1 ]; then
    printf 'Usage: sh verify.sh PATH_TO_SHA256_MANIFEST\n' >&2
    exit 2
fi
if command -v sha256sum >/dev/null 2>&1; then
    exec sha256sum -c "$1"
fi
exec shasum -a 256 -c "$1"
