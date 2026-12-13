# Build from repository root on the Pi Agent; the base image supports ARM64 when available.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    ROUTES_FILE=/config/routes.json \
    ETA_URL=http://eta-halte-a.smartbus.svc.cluster.local:8101 \
    PORT=8100

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --system --uid 10001 --create-home app

COPY processor/ /app/processor/
COPY edge/eta.py /app/edge/eta.py

USER 10001
EXPOSE 8100
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
  CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8100/health',timeout=2)"

STOPSIGNAL SIGTERM
CMD ["python", "processor/main.py"]
