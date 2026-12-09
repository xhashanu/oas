# Build from repository root: docker build -f deploy/browser/Dockerfile .
FROM mcr.microsoft.com/playwright/python:v1.50.0-noble

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    xvfb \
    openbox \
    x11vnc \
    novnc \
    websockify \
    supervisor \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
    "httpx>=0.28.0" \
    "socksio>=1.0.0" \
    "python-socks[asyncio]>=2.5" \
    "websockets>=13.0"

WORKDIR /app
COPY src/oas/infra/browser_proxy_relay.py /app/browser_proxy_relay.py
COPY deploy/browser/cdp_proxy.py /app/cdp_proxy.py
COPY deploy/browser/supervisord.conf /etc/supervisor/conf.d/supervisord.conf
COPY deploy/browser/entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh

VOLUME ["/data/browser_profile"]
EXPOSE 9222 6080 6081 8889

ENTRYPOINT ["/app/entrypoint.sh"]
