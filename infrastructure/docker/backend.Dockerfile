# syntax=docker/dockerfile:1.7
# Production-ready multi-stage Dockerfile for Nexa-AI Backend (FastAPI + Python 3.12)
# NOTE: On machines with ~3.77 GB Docker RAM, prefer running the backend natively
# on the host machine and reserving Docker memory for PostgreSQL or Qdrant.

FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY pyproject.toml ./
COPY src ./src

RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --upgrade pip \
    && /opt/venv/bin/pip install .

FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

RUN useradd --create-home --shell /usr/sbin/nologin nexa

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY alembic.ini ./
COPY alembic ./alembic
COPY src ./src

USER nexa

EXPOSE 8000

CMD ["uvicorn", "nexa_ai.main:app", "--host", "0.0.0.0", "--port", "8000"]
