# syntax=docker/dockerfile:1
# KoreAI backend (FastAPI). Build context: backend/
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# On SIGTERM, uvicorn waits at most this long (seconds) for open HTTP requests,
# then runs the app shutdown, which drains runs for SHUTDOWN_GRACE_SECONDS.
# Without a limit, one stuck connection would keep the drain from starting.
ENV UVICORN_TIMEOUT_GRACEFUL_SHUTDOWN=10

WORKDIR /app

# Install the package and its runtime dependencies first for better layer caching.
COPY pyproject.toml ./
COPY README.md* ./
COPY app ./app
RUN pip install .

# Run as an unprivileged user.
RUN useradd --create-home --uid 10001 koreai && mkdir -p /data && chown koreai /data
USER koreai

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=5 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).status == 200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
