"""
Auth de SD Pay APIs: igual a la del chatbot del equipo (OAuth2 client credentials → JWT HS256 de corta vida).

  1. POST /api/v1/auth/token  (form: grant_type=client_credentials, client_id, client_secret;
     o client_id/secret en Authorization: Basic, como lo manda Swagger)
     → {"access_token": "...", "token_type": "bearer", "expires_in": 3600}
  2. Resto de la API: header  Authorization: Bearer <access_token>
  3. Recargar = pedir otro token antes de que venza (client credentials no usa refresh tokens, RFC 6749 §4.4.3).

Mismas variables que el chatbot: AUTH_JWT_SECRET, AUTH_CLIENT_ID, AUTH_CLIENT_SECRET, AUTH_TOKEN_TTL_SECONDS.
Con el mismo AUTH_JWT_SECRET, un token emitido por cualquiera de los dos servicios sirve en el otro.
Falla cerrado: sin AUTH_* configurado, todo endpoint protegido responde 503 (nunca queda abierto).
Errores: {"detail": {"error_code": "...", "message": "..."}}.
"""
from __future__ import annotations

import base64
import binascii
import hmac
import time
from urllib.parse import unquote_plus

import jwt
from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt

ALGORITHM = "HS256"
TOKEN_URL = "/api/v1/auth/token"


class AuthError(Exception):
    def __init__(self, code: int, error_code: str, message: str):
        super().__init__(message)
        self.code, self.error_code, self.message = code, error_code, message

    def response(self) -> JsonResponse:
        r = JsonResponse({"detail": {"error_code": self.error_code, "message": self.message}}, status=self.code)
        if self.code == 401:
            r["WWW-Authenticate"] = "Bearer"
        return r


def _check_configured() -> None:
    if not (settings.AUTH_JWT_SECRET and settings.AUTH_CLIENT_ID and settings.AUTH_CLIENT_SECRET):
        raise AuthError(503, "AUTH_NOT_CONFIGURED", "Falta configurar AUTH_JWT_SECRET, AUTH_CLIENT_ID y AUTH_CLIENT_SECRET.")
    if len(settings.AUTH_JWT_SECRET) < 32:
        raise AuthError(503, "AUTH_NOT_CONFIGURED", "AUTH_JWT_SECRET debe tener al menos 32 caracteres.")


def client_from_basic(request) -> tuple[str, str] | None:
    """Credenciales del cliente vía 'Authorization: Basic base64(id:secret)' (RFC 6749 §2.3.1).
    Swagger las manda así por defecto en el flujo client credentials."""
    scheme, _, value = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "basic":
        return None
    try:
        client_id, sep, client_secret = base64.b64decode(value).decode().partition(":")
    except (ValueError, UnicodeDecodeError, binascii.Error):
        return None
    return (unquote_plus(client_id), unquote_plus(client_secret)) if sep else None


def issue_token(client_id: str, client_secret: str) -> dict:
    _check_configured()
    # compare_digest en ambos (sin cortocircuito) para no filtrar por tiempo cuál de los dos falló
    ok_id = hmac.compare_digest(client_id.encode(), settings.AUTH_CLIENT_ID.encode())
    ok_secret = hmac.compare_digest(client_secret.encode(), settings.AUTH_CLIENT_SECRET.encode())
    if not (ok_id and ok_secret):
        raise AuthError(401, "INVALID_CLIENT", "Credenciales inválidas.")
    now = int(time.time())
    ttl = settings.AUTH_TOKEN_TTL_SECONDS
    token = jwt.encode({"sub": client_id, "iat": now, "exp": now + ttl}, settings.AUTH_JWT_SECRET, algorithm=ALGORITHM)
    return {"access_token": token, "token_type": "bearer", "expires_in": ttl}


def _parse_bearer(header: str | None) -> str | None:
    """'Bearer <token>' → token. Tolera lo que se pega a mano por error: 'Bearer Bearer x', comillas."""
    scheme, _, token = (header or "").partition(" ")
    if scheme.lower() != "bearer":
        return None
    token = token.strip().strip('"')
    if token.lower().startswith("bearer "):
        token = token[7:].strip().strip('"')
    return token or None


def require_token(request) -> str:
    """Valida el JWT del request. Devuelve el client_id (claim `sub`) o lanza AuthError."""
    _check_configured()
    token = _parse_bearer(request.headers.get("Authorization"))
    if token is None:
        raise AuthError(401, "UNAUTHORIZED", "Falta el header Authorization: Bearer <token>.")
    try:
        claims = jwt.decode(
            token,
            settings.AUTH_JWT_SECRET,
            algorithms=[ALGORITHM],  # lista fija: bloquea alg=none y confusión de algoritmos
            options={"require": ["exp", "iat", "sub"]},
        )
    except jwt.ExpiredSignatureError:
        raise AuthError(401, "TOKEN_EXPIRED", "Token expirado: pide uno nuevo en /api/v1/auth/token.")
    except jwt.InvalidTokenError:
        raise AuthError(401, "INVALID_TOKEN", "Token inválido.")
    return claims["sub"]


@csrf_exempt
def token(request):
    """POST /api/v1/auth/token: intercambia client_id + client_secret por un JWT de corta vida."""
    if request.method != "POST":
        return JsonResponse({"detail": "Método no permitido, usa POST."}, status=405)
    if request.POST.get("grant_type") != "client_credentials":
        return JsonResponse({"detail": {"error_code": "UNSUPPORTED_GRANT_TYPE", "message": "Solo grant_type=client_credentials."}}, status=400)
    client_id, client_secret = client_from_basic(request) or (request.POST.get("client_id") or "", request.POST.get("client_secret") or "")
    try:
        r = JsonResponse(issue_token(client_id, client_secret))
    except AuthError as e:
        r = e.response()
    r["Cache-Control"] = "no-store"  # RFC 6749 §5.1
    return r
