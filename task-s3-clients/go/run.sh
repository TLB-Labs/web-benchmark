#!/usr/bin/env bash
set -euo pipefail
go version
export GOMAXPROCS=4
cp -r /harness/go /tmp/s3-go
cd /tmp/s3-go
go build -mod=readonly -o /tmp/s3-check .
go version -m /tmp/s3-check
/tmp/s3-check
