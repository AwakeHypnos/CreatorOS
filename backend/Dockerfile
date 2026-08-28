FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app
COPY backend/pyproject.toml backend/uv.lock ./
COPY backend/src ./src
RUN uv sync --frozen --no-dev

COPY backend/migrations ./migrations
COPY backend/alembic.ini ./alembic.ini

RUN useradd --create-home --uid 10001 creatoros && chown -R creatoros:creatoros /app
USER creatoros

EXPOSE 8000
CMD ["uvicorn", "creatoros.bootstrap.api:app", "--host", "0.0.0.0", "--port", "8000"]
