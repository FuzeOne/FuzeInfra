FROM python:3.12.16-alpine3.25

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --no-compile -r /app/requirements.txt
COPY exporter.py /app/exporter.py

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LISTEN_PORT=9120 \
    POLL_INTERVAL_SECONDS=60 \
    HISTORY_POLL_INTERVAL_SECONDS=900 \
    HISTORY_DAYS=30 \
    HISTORY_MAX_PAGES=10 \
    STALE_RUN_AGE_HOURS=24

RUN adduser -D -u 10001 exporter
USER 10001

EXPOSE 9120
CMD ["python", "/app/exporter.py"]
