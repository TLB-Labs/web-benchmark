FROM docker.io/dunglas/frankenphp:1.14.0-php8.5-trixie@sha256:bda40c0792d700716b9cb47c9672b0907489358bc1baf2799d77a262eff439e5 AS php-base
WORKDIR /app
ENV APP_ENV=prod APP_DEBUG=0 XDG_DATA_HOME=/app/var

FROM php-base AS build
RUN --mount=type=bind,source=.build,target=/pins \
    dpkg -i /pins/deb/*.deb && docker-php-ext-install -j2 pdo_pgsql
COPY composer.json composer.lock ./
COPY bin bin
COPY config config
COPY migrations migrations
COPY public public
COPY src src
COPY .build/time-zones.txt contract/time-zones.txt
RUN --mount=type=bind,source=.build,target=/pins \
    COMPOSER_DISABLE_NETWORK=1 COMPOSER_ALLOW_SUPERUSER=1 COMPOSER_CACHE_READ_ONLY=1 COMPOSER_CACHE_DIR=/pins/composer-cache \
    php /pins/composer.phar install --no-dev --prefer-dist --optimize-autoloader --no-interaction --no-progress \
    && php bin/console cache:clear --no-interaction \
    && install -d -m 0700 /app/var/run \
    && chown -R www-data:www-data var

FROM php-base AS production
RUN --mount=type=bind,source=.build,target=/pins \
    dpkg -i /pins/deb/libpq5_*.deb
COPY --from=build /usr/local/lib/php/extensions/ /usr/local/lib/php/extensions/
COPY --from=build /usr/local/etc/php/conf.d/docker-php-ext-*.ini /usr/local/etc/php/conf.d/
COPY --from=build /app/ /app/
RUN cp /usr/local/etc/php/php.ini-production /usr/local/etc/php/php.ini \
    && php -r 'exit(PHP_VERSION === "8.5.13" && PHP_ZTS && phpversion("pdo_pgsql") === "8.5.13" && phpversion("Zend OPcache") === "8.5.13" ? 0 : 1);' \
    && frankenphp version | grep -F 'FrankenPHP v1.14.0 PHP 8.5.13 Caddy v2.11.9 '
COPY entries/php-fpm/php.ini /usr/local/etc/php/conf.d/zz-web-benchmark.ini
COPY entries/frankenphp-worker/Caddyfile /etc/frankenphp/Caddyfile
USER www-data
HEALTHCHECK NONE
STOPSIGNAL SIGTERM
ENTRYPOINT ["frankenphp"]
CMD ["run", "--config", "/etc/frankenphp/Caddyfile", "--adapter", "caddyfile"]
