FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /srv

RUN useradd --create-home --uid 10001 appuser

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY data ./data
RUN mkdir -p /srv/state && chown -R appuser:appuser /srv

USER appuser

# The database lives under /srv/state. On hosts with an ephemeral disk it is rebuilt from
# the bundled files at start (SEED_ON_START). Mount a volume at /srv/state to keep it.
ENV DB_PATH=/srv/state/service.db \
    DATA_DIR=/srv/data \
    SEED_ON_START=true \
    PORT=8000

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=15s \
    CMD python -c "import os,urllib.request as u; u.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('PORT','8000'), timeout=2)"

# One worker: SQLite allows a single writer. No access log, so request paths never reach logs.
CMD ["sh", "-c", "exec uvicorn app.main:create_app --factory --host 0.0.0.0 --port ${PORT} --workers 1 --no-access-log"]
