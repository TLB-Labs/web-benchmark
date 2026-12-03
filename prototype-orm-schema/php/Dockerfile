FROM php:8.5.13-cli-trixie
COPY --from=composer:2 /usr/bin/composer /usr/bin/composer
RUN apt-get update && apt-get install -y --no-install-recommends libpq-dev unzip && docker-php-ext-install -j2 pdo_pgsql && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY composer.* ./
RUN COMPOSER_ALLOW_SUPERUSER=1 composer install --no-interaction --no-progress
