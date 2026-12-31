FROM ghcr.io/astral-sh/uv:0.11 AS uv
FROM node:22-slim AS next-ui
WORKDIR /build/cortex-ui
COPY cortex-ui/package.json cortex-ui/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY cortex-ui ./
RUN npm run build

FROM python:3.12-slim
COPY --from=uv /uv /bin/uv
WORKDIR /app/super-cortex

COPY pyproject.toml README.md ./
COPY src ./src
COPY --from=next-ui /build/cortex-ui/dist /app/cortex-ui-dist

RUN uv pip install --system --no-cache . \
    && useradd --system --uid 10001 --create-home cortex \
    && install -d -o cortex -g cortex /data/super-cortex

ENV CORTEX_MANAGED_HOME=/data/super-cortex
ENV SUPER_CORTEX_DB_PATH=/data/super-cortex/provenance.db
ENV SUPER_CORTEX_UI_DIR=/app/cortex-ui-dist
ENV SUPER_CORTEX_NEXT_UI_DIST=/app/cortex-ui-dist
USER cortex
EXPOSE 8420
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import os, urllib.request; port = os.getenv('PORT', '8420'); urllib.request.urlopen(f'http://127.0.0.1:{port}/healthz', timeout=3)"
VOLUME ["/data/super-cortex"]
CMD ["sh", "-c", "python -m super_cortex.api --host 0.0.0.0 --port ${PORT:-8420} --next-ui-dist /app/cortex-ui-dist"]
