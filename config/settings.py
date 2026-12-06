"""SD Pay APIs: proyecto Django mínimo, solo API (sin base de datos ni login)."""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

# "or": una variable vacía en el .env (como en .env.example) usa el valor por defecto.
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY") or "solo-para-desarrollo-cambiar-en-produccion"
DEBUG = (os.environ.get("DJANGO_DEBUG") or "true").lower() == "true"
ALLOWED_HOSTS = [h.strip() for h in (os.environ.get("DJANGO_ALLOWED_HOSTS") or "127.0.0.1,localhost").split(",") if h.strip()]
# Cloud Run asigna la URL al desplegar (https://<servicio>-<hash>.<región>.run.app) y define K_SERVICE:
# en ese caso se acepta cualquier subdominio .run.app sin configurar nada.
if os.environ.get("K_SERVICE"):
    ALLOWED_HOSTS.append(".run.app")

INSTALLED_APPS = ["boletas"]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
DATABASES = {}
USE_TZ = True
LANGUAGE_CODE = "es-cl"
TIME_ZONE = "America/Santiago"

# Una foto de 8 MB en base64 pesa ~11 MB: subir el límite de Django (2,5 MB por defecto).
DATA_UPLOAD_MAX_MEMORY_SIZE = 12 * 1024 * 1024

# Token para consumir la API (Authorization: Bearer ...). Sin token, todos los endpoints responden 401.
SDPAY_API_TOKEN = os.environ.get("SDPAY_API_TOKEN", "")
