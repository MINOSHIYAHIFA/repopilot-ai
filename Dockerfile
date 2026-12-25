# syntax=docker/dockerfile:1
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    REPOPILOT_DATA_DIR=/data \
    REPOPILOT_REPORTS_DIR=/app/reports \
    REPOPILOT_DATASET=/app/benchmarks/dataset.json \
    REPOPILOT_LLM_PROVIDER=offline

WORKDIR /app

# Install RepoPilot plus the static-analysis tools it invokes via
# `python -m ruff` / `python -m bandit`, so `static_only` and `llm_rag_static`
# have real signals inside the container. The optional `rag` extra
# (sentence-transformers + chromadb) is intentionally not installed: it is
# large and unnecessary for the offline default stack.
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir ".[static]"

# Bundled benchmark dataset and generated reports (the checked-in reports were
# produced with the deterministic offline provider, not an LLM).
COPY benchmarks ./benchmarks
COPY reports ./reports

# Run unprivileged; /data holds the SQLite app DB and vector store.
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin repopilot \
    && mkdir -p /data \
    && chown -R repopilot:repopilot /data /app
USER repopilot

VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3).status == 200 else 1)"]

CMD ["repopilot", "serve", "--host", "0.0.0.0", "--port", "8000"]
