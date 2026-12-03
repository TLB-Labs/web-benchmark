FROM rust:1.100.1-slim-trixie
WORKDIR /prototype
ENV TOKIO_WORKER_THREADS=2
COPY Cargo.* ./
COPY src ./src
COPY migrations ./migrations
COPY probe /usr/local/bin/probe
RUN --mount=type=cache,id=queue-recovery-laravel-rust-target,target=/prototype/target cargo build --locked --jobs 2 && cp target/debug/app /usr/local/bin/
