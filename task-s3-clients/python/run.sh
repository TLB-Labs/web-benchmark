#!/usr/bin/env bash
set -euo pipefail
python --version
status=0
for kind in sync async; do
  python -m venv "/tmp/s3-$kind"
  py="/tmp/s3-$kind/bin/python"
  "$py" -m pip install --disable-pip-version-check -r "python/requirements-$kind.txt"
  "$py" -m pip freeze
  "$py" -u python/check.py "$kind" || status=1
  if [[ $kind == sync ]]; then
    "$py" -m pip install --disable-pip-version-check "awscrt==0.38.0"
    "$py" -u python/check.py crt || status=1
  fi
done
exit "$status"
