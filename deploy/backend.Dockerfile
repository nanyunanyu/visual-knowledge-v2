FROM node:22-alpine AS codex
RUN npm install --prefix /tmp/codex-npm @openai/codex@0.164.0 \
    && manifest="$(find /tmp/codex-npm -type f -name codex-package.json | head -n 1)" \
    && test -n "$manifest" \
    && cp -a "$(dirname "$manifest")" /opt/codex \
    && rm -rf /opt/codex/codex-resources/voice \
    && chmod -R a+rX /opt/codex

FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1
ARG WORKBENCH_UID=1000
RUN apt-get update && apt-get install -y --no-install-recommends bubblewrap libatomic1 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /workbench
COPY backend/pyproject.toml /tmp/dependencies/pyproject.toml
RUN mkdir -p /tmp/dependencies/app && touch /tmp/dependencies/app/__init__.py \
    && pip install --no-cache-dir /tmp/dependencies \
    && useradd --uid "$WORKBENCH_UID" --gid users --create-home workbench
COPY --from=codex /opt/codex /opt/codex
RUN ln -sf /opt/codex/bin/codex /usr/local/bin/codex \
    && ln -sf /opt/codex/bin/codex-code-mode-host /usr/local/bin/codex-code-mode-host
RUN install -d -o workbench -g users /workbench/data/images /workbench/v1-images \
    && install -d -m 0700 -o workbench -g users /workbench/data/.secrets
COPY backend /workbench/backend
COPY collectors /workbench/collectors
ENV PYTHONPATH=/workbench/backend DATA_DIR=/workbench/data
USER workbench
