FROM docker.io/library/golang:1.27.4-trixie@sha256:e65b9442d27a8cbb2fde9128832d75154664528d8ab6b5b6e951800d613cc12a AS build

WORKDIR /build/implementations/gin
ENV CGO_ENABLED=0 GOTOOLCHAIN=local GOPROXY=file:///pins/modproxy GOSUMDB=off

COPY go.mod go.sum sqlc.yaml ./
COPY cmd cmd
COPY internal internal
RUN --mount=type=bind,source=.build,target=/pins \
    test "$(go env GOVERSION)" = "go1.27.4" \
    && mkdir -p /tmp/sqlc /build/schema \
    && tar -xzf /pins/sqlc.tar.gz -C /tmp/sqlc sqlc \
    && test "$(/tmp/sqlc/sqlc version)" = "v1.31.1" \
    && ln -s /pins/schema /build/schema/migrations \
    && cp -R internal/store/db /tmp/committed-db \
    && rm -r internal/store/db \
    && /tmp/sqlc/sqlc generate \
    && diff -ru /tmp/committed-db internal/store/db \
    && cp go.sum /tmp/go.sum \
    && go build -mod=readonly -pgo=off -trimpath -o /out/web-benchmark ./cmd/web-benchmark \
    && cmp go.sum /tmp/go.sum

FROM gcr.io/distroless/static-debian13:nonroot@sha256:89e00a7e78df216bcbf495e7f43135f03ddbd3e98024a4104731872d6c8cf3c6 AS production

COPY --from=build /out/web-benchmark /usr/local/bin/web-benchmark
COPY .build/time-zones.txt /app/time-zones.txt
USER 65532:65532
STOPSIGNAL SIGTERM
CMD ["/usr/local/bin/web-benchmark", "serve"]
