FROM ghcr.io/astral-sh/uv:0.11.1 AS uv
FROM python:3.12-slim-bookworm AS python
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH"
COPY pyproject.toml uv.lock ./
COPY vendor/ vendor/
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --group server --no-install-project --link-mode=copy

COPY src/ src/
ENV PYTHONPATH=/app/src

FROM python AS schema
COPY server/desk/__init__.py server/desk/models.py server/desk/schema.py server/desk/
RUN mkdir -p web/src && python -m server.desk.schema

FROM node:22-bookworm-slim AS frontend
WORKDIR /web
COPY web/package*.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --ignore-scripts --no-audit --no-fund
COPY web/ ./
COPY --from=schema /app/web/src/contract.json src/contract.json
RUN node schema.mjs && ./node_modules/.bin/vite build

FROM python AS runtime
COPY examples/ examples/
COPY server/ server/
COPY --from=frontend /web/dist web/dist
RUN mkdir -p /data && chown 10001:10001 /data
USER 10001:10001
ENV HOME=/tmp
CMD ["python", "-m", "server.stack.desk"]
