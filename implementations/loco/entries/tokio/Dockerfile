FROM docker.io/library/rust@sha256:6a8589f7477584a6dc4e8a573a3469fd8ce973e6c8124089da5bf37820d1c780 AS build

WORKDIR /build
COPY Cargo.toml Cargo.lock ./
COPY entries/tokio/artifacts.toml ./
RUN --mount=type=bind,source=.build/crates,target=/crates \
    set -eu; \
    mkdir /vendor .cargo; \
    awk -F '"' '$2 ~ /\/crates\// { sub(/^.*\//, "", $2); print $4, $2 }' artifacts.toml > crate-checksums; \
    test -s crate-checksums; \
    while read -r checksum archive; do \
        printf '%s  %s\n' "$checksum" "/crates/$archive" | sha256sum --check --status; \
        tar -xzf "/crates/$archive" -C /vendor; \
        printf '{"files":{},"package":"%s"}\n' "$checksum" > "/vendor/${archive%.crate}/.cargo-checksum.json"; \
    done < crate-checksums; \
    printf '[source.crates-io]\nreplace-with = "vendor"\n[source.vendor]\ndirectory = "/vendor"\n' > .cargo/config.toml

COPY src ./src
COPY config ./config
COPY migrations ./migrations
COPY .build/time-zones.txt ./.build/time-zones.txt
RUN --mount=type=cache,id=wb-loco-rust-1.100.1-amd64,target=/build/target,sharing=locked \
    cargo build --release --locked --offline --jobs 2 \
    && cp target/release/wb-loco /usr/local/bin/wb-loco

FROM gcr.io/distroless/cc-debian13@sha256:183a1ca2168a459d8579d0cbaa83b70e85a574616c44bee6f923f740f945756c AS production
COPY --from=build /usr/local/bin/wb-loco /usr/local/bin/wb-loco
WORKDIR /app
COPY --from=build /build/config ./config
USER 65532:65532
ENTRYPOINT ["/usr/local/bin/wb-loco"]
CMD ["serve"]
