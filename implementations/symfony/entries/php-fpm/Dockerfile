FROM docker.io/library/php:8.5.13-fpm-trixie@sha256:24e0eb7bb938909b53c39fd9039d7eb53defa4620f3e57a80efa5556565497ad AS php-base
WORKDIR /app
ENV APP_ENV=prod APP_DEBUG=0

FROM php-base AS build
RUN --mount=type=bind,source=.build,target=/pins \
    dpkg -i /pins/deb/*.deb && docker-php-ext-install -j2 pdo_pgsql pcntl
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
    && chown -R www-data:www-data var

FROM php-base AS production
RUN --mount=type=bind,source=.build,target=/pins \
    dpkg -i /pins/deb/libpq5_*.deb
COPY --from=build /usr/local/lib/php/extensions/ /usr/local/lib/php/extensions/
COPY --from=build /usr/local/etc/php/conf.d/docker-php-ext-*.ini /usr/local/etc/php/conf.d/
COPY --from=build /app/ /app/
RUN cp /usr/local/etc/php/php.ini-production /usr/local/etc/php/php.ini \
    && rm /usr/local/etc/php-fpm.d/*.conf \
    && php -r 'exit(PHP_VERSION === "8.5.13" && phpversion("pdo_pgsql") === "8.5.13" && phpversion("pcntl") === "8.5.13" && phpversion("Zend OPcache") === "8.5.13" ? 0 : 1);'
COPY entries/php-fpm/php.ini /usr/local/etc/php/conf.d/zz-web-benchmark.ini
COPY entries/php-fpm/fpm.conf /usr/local/etc/php-fpm.d/web-benchmark.conf
STOPSIGNAL SIGQUIT
CMD ["php-fpm", "--nodaemonize"]
