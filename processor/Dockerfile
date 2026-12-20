# Build dari akar repositori pada host ARM64 yang diizinkan.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PORT=8100

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --system --uid 10001 --create-home app

COPY processor/ /app/processor/
COPY edge/eta.py /app/edge/eta.py
COPY simulator/routes.json /app/simulator/routes.json

USER 10001
EXPOSE 8100
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
  CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:'+os.environ['PORT']+'/health',timeout=2)"

STOPSIGNAL SIGTERM
CMD ["python", "processor/main.py"]
