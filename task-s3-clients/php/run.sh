#!/usr/bin/env bash
set -euo pipefail
php --version >&2
mkdir -p /tmp/s3-php
cp /harness/php/{composer.json,check.php,unzip} /tmp/s3-php
cd /tmp/s3-php
chmod +x unzip
export PATH="/tmp/s3-php:$PATH"
php -r 'copy("https://getcomposer.org/download/2.11.3/composer.phar", "composer.phar") || exit(1);'
printf '%s  %s\n' 04f8b003da4e3a2459056591fbfebd02b4dc3e5adeb158616b90cf55a65113ec composer.phar | sha256sum -c - >&2
export COMPOSER_ALLOW_SUPERUSER=1 COMPOSER_CACHE_DIR=/cache COMPOSER_MAX_PARALLEL_HTTP=4
if [[ ${1:-} == lock ]]; then
  php composer.phar update --no-install --no-interaction >&2
  cat composer.lock
  exit 0
fi
cp /harness/php/composer.lock .
php composer.phar install --no-interaction --no-progress
php composer.phar show --installed
php check.php
