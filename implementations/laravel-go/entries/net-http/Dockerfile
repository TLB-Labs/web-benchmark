FROM docker.io/library/golang:1.27.4-trixie@sha256:e65b9442d27a8cbb2fde9128832d75154664528d8ab6b5b6e951800d613cc12a AS build

WORKDIR /build
ENV CGO_ENABLED=0 GOTOOLCHAIN=local GOPROXY=file:///pins/modproxy GOSUMDB=off

COPY go.mod go.sum main.go ./
COPY app app
COPY bootstrap bootstrap
RUN --mount=type=bind,source=.build,target=/pins \
    test "$(go env GOVERSION)" = "go1.27.4" \
    && cp go.sum /tmp/go.sum \
    && go build -mod=readonly -pgo=off -trimpath -o /out/web-benchmark . \
    && cmp go.sum /tmp/go.sum

FROM docker.io/library/debian:trixie-slim@sha256:ab3b3c8c5159eebfca4376430132d53c4d425f869c765ecbe47177a030da575d AS production

WORKDIR /app
COPY --from=build /out/web-benchmark /usr/local/bin/web-benchmark
COPY .build/time-zones.txt /app/time-zones.txt
COPY .build/tzdata.whl /app/tzdata.whl
USER 65532:65532
STOPSIGNAL SIGTERM
CMD ["/usr/local/bin/web-benchmark", "serve"]
