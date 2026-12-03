FROM rust:1.100.1-slim-trixie
WORKDIR /prototype
ENV SQLX_OFFLINE=true
COPY Cargo.* ./
COPY src ./src
RUN --mount=type=cache,id=queue-recovery-apalis-target,target=/prototype/target cargo build --locked --jobs 2 && cp target/debug/probe /usr/local/bin/
