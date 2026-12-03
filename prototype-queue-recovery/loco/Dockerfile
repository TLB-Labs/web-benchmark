FROM rust:1.100.1-slim-trixie
WORKDIR /prototype
COPY Cargo.* ./
COPY src ./src
RUN cargo build --locked --jobs 2 && cp target/debug/probe /usr/local/bin/
