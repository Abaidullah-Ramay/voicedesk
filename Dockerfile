# VoiceDesk API (and optional LiveKit worker) image. Fixture mode works with no credentials.
FROM python:3.12-slim AS base

COPY --from=ghcr.io/astral-sh/uv:0.13.5 /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1

WORKDIR /app
RUN groupadd --system app && useradd --system --gid app --home-dir /app app

# Dependencies first for layer caching; the lockfile is authoritative (--frozen).
COPY pyproject.toml uv.lock .python-version README.md ./
RUN uv sync --frozen --no-dev --extra livekit --no-install-project

COPY src ./src
COPY data/fixtures ./data/fixtures
RUN uv sync --frozen --no-dev --extra livekit \
    && mkdir -p /app/.runtime && chown -R app:app /app/.runtime

USER app
ENV PATH="/app/.venv/bin:$PATH" \
    VOICEDESK_API_HOST=0.0.0.0 \
    VOICEDESK_RUNTIME_DIR=/app/.runtime
EXPOSE 8108

# Readiness, not just liveness: /readyz checks the database and catalog.
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"VOICEDESK_API_PORT\", \"8108\")}/readyz', timeout=2)"]

CMD ["voicedesk", "api"]
