FROM ghcr.io/astral-sh/uv@sha256:aa68833df3c4719948a57565dc7e2e7c536acd1dd63145ebc4ffbfb721c82116 AS uv

FROM docker.io/library/python@sha256:080b4f1282edb604b21e61dfca35d1d215ed6cd1c17de27ccfc34e6fadc4ee49 AS build
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /build
COPY requirements.lock .
COPY entries/uvicorn/staged/wheels/ /wheels/
RUN test "$(python --version)" = "Python 3.14.10" \
    && test "$(uv --version | cut -d ' ' -f 2)" = "0.13.12" \
    && uv venv --offline --no-python-downloads --python /usr/local/bin/python /opt/venv \
    && uv pip install --python /opt/venv/bin/python --offline --no-build --no-index \
        --find-links /wheels --require-hashes --compile-bytecode -r requirements.lock \
    && uv pip check --python /opt/venv/bin/python

FROM docker.io/library/python@sha256:080b4f1282edb604b21e61dfca35d1d215ed6cd1c17de27ccfc34e6fadc4ee49 AS production
ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONTZPATH="" \
    PSYCOPG_IMPL=binary
WORKDIR /app
COPY --from=build /opt/venv /opt/venv
COPY wb_fastapi/ wb_fastapi/
COPY alembic.ini .
COPY alembic/ alembic/
COPY entries/uvicorn/staged/time-zones.txt wb_fastapi/directory/time-zones.txt
USER 10001:10001
