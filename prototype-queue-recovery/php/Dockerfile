FROM php:8.5.13-cli-trixie
RUN apt-get update && apt-get install -y --no-install-recommends libpq-dev unzip \
    && docker-php-ext-install -j2 pdo_pgsql pcntl \
    && pecl install redis-6.3.0 && docker-php-ext-enable redis \
    && rm -rf /var/lib/apt/lists/*
COPY --from=composer:2.11.3 /usr/bin/composer /usr/bin/composer
WORKDIR /prototype
COPY composer.* ./
RUN composer install --no-interaction --prefer-dist --no-autoloader
COPY . .
RUN composer dump-autoload --no-interaction \
    && mkdir -p bootstrap/cache storage/framework/cache storage/logs
