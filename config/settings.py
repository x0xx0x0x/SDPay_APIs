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

# Fotos de celular de hasta 25 MB; en base64 (JSON) pesan ~33,4 MB: subir el límite de Django (2,5 MB por defecto).
DATA_UPLOAD_MAX_MEMORY_SIZE = 36 * 1024 * 1024

# Auth igual al chatbot del equipo: OAuth2 client credentials → JWT HS256 (boletas/auth.py).
# Sin estas variables, los endpoints protegidos responden 503 (nunca quedan abiertos).
AUTH_JWT_SECRET = os.environ.get("AUTH_JWT_SECRET", "")        # ≥ 32 caracteres; firma los JWT
AUTH_CLIENT_ID = os.environ.get("AUTH_CLIENT_ID", "")
AUTH_CLIENT_SECRET = os.environ.get("AUTH_CLIENT_SECRET", "")
AUTH_TOKEN_TTL_SECONDS = int(os.environ.get("AUTH_TOKEN_TTL_SECONDS") or 3600)
