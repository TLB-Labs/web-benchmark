FROM rust:1.100.1-slim-trixie
RUN apt-get update && apt-get install -y --no-install-recommends build-essential pkg-config libssl-dev && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY Cargo.* ./
RUN mkdir src && printf 'fn main() {}\n' > src/main.rs && cargo build --locked -j 2
COPY src/ src/
COPY migrations/ migrations/
RUN touch src/main.rs && cargo build --locked -j 2
ENV DB_TIME_PRECISION=6
CMD ["sh", "-ec", "target/debug/prototype-laravel-rust migrate --force && target/debug/prototype-laravel-rust migrate:status && target/debug/prototype-laravel-rust probe"]
