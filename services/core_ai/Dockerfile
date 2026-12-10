# syntax=docker/dockerfile:1.7

FROM python:3.12-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

COPY pyproject.toml uv.lock* ./
RUN uv sync --no-dev --no-install-project

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
COPY scripts ./scripts

FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

RUN apt-get update && \
    apt-get install -y --no-install-recommends fonts-liberation fonts-dejavu-core && \
    rm -rf /var/lib/apt/lists/*

RUN groupadd --gid 10001 coreai && \
    useradd --uid 10001 --gid 10001 --shell /usr/sbin/nologin --create-home coreai

WORKDIR /app

COPY --from=builder --chown=coreai:coreai /app /app
RUN mkdir -p /app/data/local_storage && chown -R coreai:coreai /app/data

USER coreai

EXPOSE 8020

HEALTHCHECK --interval=15s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8020/health/live', timeout=3)"

ENV UVICORN_WORKERS=2

CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port 8020 --workers ${UVICORN_WORKERS:-2} --loop uvloop --http httptools --timeout-keep-alive 30"]
