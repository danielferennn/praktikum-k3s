# Image layanan ETA edge — satu image dipakai untuk Halte A dan Halte B.
# Build dari root repositori:  docker build -f edge/Dockerfile -t smartbus-edge:1.0.0 .
FROM python:3.12-slim

ARG APP_VERSION=1.0.0
ARG DWELL_TIME_S=0

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ROUTES_FILE=/app/routes.json \
    STOP_ID=halte-a \
    PORT=8101 \
    APP_VERSION=${APP_VERSION} \
    DWELL_TIME_S=${DWELL_TIME_S}

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

RUN useradd --system --uid 10001 --create-home app
COPY edge/ /app/edge/
COPY simulator/routes.json /app/routes.json

USER 10001
EXPOSE 8101

HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
  CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:'+os.getenv('PORT','8101')+'/health',timeout=2)"

STOPSIGNAL SIGTERM
CMD ["python", "edge/main.py"]
