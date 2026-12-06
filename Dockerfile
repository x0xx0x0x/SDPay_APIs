# SD Pay APIs: microservicio de boletas (OCR con IA + división de la cuenta)
#
#   docker build -t sdpay-apis .
#   docker run --rm -p 8000:8000 --env-file .env sdpay-apis
#   -> http://127.0.0.1:8000/boletas/api/docs/
#
# Las claves NO van en la imagen: solo se copian manage.py, config/ y boletas/ (nunca el .env).
# Se pasan al correr con --env-file o en el panel del hosting.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000 \
    DJANGO_DEBUG=false

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt "gunicorn>=23.0"

COPY manage.py ./
COPY config/ ./config/
COPY boletas/ ./boletas/

# Sin privilegios de root dentro del contenedor
RUN useradd --create-home --uid 1000 sdpay
USER sdpay

EXPOSE 8000

# La especificación OpenAPI es pública: sirve para saber si el servicio responde, sin token.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8000\")}/boletas/api/openapi.json', timeout=4)"

# gthread: varias boletas a la vez (la espera al LLM es I/O). Timeout alto: el LLM puede reintentar.
CMD ["sh", "-c", "exec gunicorn config.wsgi:application --bind 0.0.0.0:${PORT} --workers 2 --worker-class gthread --threads 4 --timeout 180 --access-logfile -"]
