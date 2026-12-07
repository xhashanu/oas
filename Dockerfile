# Stage 1: Build React SPA
FROM node:22-alpine AS frontend-builder
WORKDIR /app/frontend
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# Stage 2: Python runtime
FROM python:3.11-slim
WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml alembic.ini README.md ./
COPY migrations/ ./migrations/
COPY src/ ./src/
COPY --from=frontend-builder /app/src/oas/transport/api/static ./src/oas/transport/api/static

RUN pip install --no-cache-dir -e ".[postgres,mariadb]"

EXPOSE 8766 8765
CMD ["oas", "api", "--host", "0.0.0.0", "--port", "8766"]
