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

RUN apt-get update && apt-get install -y --no-install-recommends git curl ca-certificates && rm -rf /var/lib/apt/lists/*

# Install official prebuilt lychee binary (falls back cleanly to SafeHttpClient if unavailable)
RUN arch="$(uname -m)" && \
    if [ "$arch" = "aarch64" ] || [ "$arch" = "arm64" ]; then target="aarch64-unknown-linux-gnu"; else target="x86_64-unknown-linux-gnu"; fi && \
    curl -fsSL "https://github.com/lycheeverse/lychee/releases/latest/download/lychee-${target}.tar.gz" -o /tmp/lychee.tar.gz && \
    mkdir -p /tmp/lychee-unpack && \
    tar -xzf /tmp/lychee.tar.gz -C /tmp/lychee-unpack && \
    find /tmp/lychee-unpack -type f -name lychee -exec install -m 0755 {} /usr/local/bin/lychee \; && \
    rm -rf /tmp/lychee.tar.gz /tmp/lychee-unpack

COPY pyproject.toml alembic.ini README.md ./
COPY migrations/ ./migrations/
COPY src/ ./src/
COPY --from=frontend-builder /app/src/oas/transport/api/static ./src/oas/transport/api/static

RUN pip install --no-cache-dir -e ".[postgres,mariadb]"

EXPOSE 8766 8765
CMD ["oas", "api", "--host", "0.0.0.0", "--port", "8766"]
