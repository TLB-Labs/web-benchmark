FROM postgres:18
ENV PGDATA=/pgdata POSTGRES_PASSWORD=x POSTGRES_HOST_AUTH_METHOD=trust
COPY seed.sql /docker-entrypoint-initdb.d/
RUN mkdir -p /pgdata && chown postgres:postgres /pgdata
RUN cp /usr/local/bin/docker-entrypoint.sh /tmp/e.sh && gosu postgres bash -c "initdb -D /pgdata -A trust >/dev/null && echo host all all all trust >> /pgdata/pg_hba.conf && pg_ctl -D /pgdata -w start && psql -U postgres -f /docker-entrypoint-initdb.d/seed.sql && pg_ctl -D /pgdata -w stop"
