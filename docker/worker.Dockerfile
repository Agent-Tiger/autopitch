# Cloud worker: api backend (visitor API keys) + free screens. No Claude CLI, no secrets baked in.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8 \
    AUTOPITCH_HOME=/data/autopitch AUTOPITCH_BACKEND=api ENGINE_SRC=/app/engine/src

RUN useradd --create-home --uid 10001 worker && mkdir -p /data/autopitch && chown -R worker /data

WORKDIR /app
COPY engine/pyproject.toml engine/setup.py engine/
COPY engine/src engine/src
COPY worker/requirements.txt worker/requirements.txt
RUN pip install --no-cache-dir -e "./engine[api]" -r worker/requirements.txt
COPY worker/worker.py worker/worker.py

# Code is read-only to the job processes; only /data is writable.
RUN chmod -R a-w /app
USER worker
VOLUME ["/data"]
CMD ["python", "worker/worker.py", "--runner", "cloud", "--concurrency", "2"]
