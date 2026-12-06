"""SD Pay · API JSON de boletas.

    GET  /boletas/api/estado/       cadena de modelos configurada (sin claves)
    POST /boletas/api/escanear/     multipart "boleta"  o  JSON {"imagen_b64": "..."}  -> boleta leída y validada
    POST /boletas/api/dividir/      JSON {"lineas", "descuento_clp", "propina_clp", "asignacion", "propina"} -> partes
    GET  /boletas/api/docs/         Swagger UI (documentación interactiva)
    GET  /boletas/api/openapi.json  especificación OpenAPI 3 (boletas/openapi.json)

Autenticación: "Authorization: Bearer <SDPAY_API_TOKEN>".
Errores: {"detail": "..."} con 400/401/405/413/422/502.
Ningún endpoint crea cobros: cobrar siempre requiere la confirmación de una persona.
"""
import base64
import binascii
import hmac
import json
from functools import wraps

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET

from boletas import parser
from boletas.dividir import dividir, unidades

MAX_CUERPO = 12 * 1024 * 1024  # base64 de una imagen de 8 MB
OPENAPI = parser.AQUI / "openapi.json"


def _error(detalle: str, codigo: int) -> JsonResponse:
    return JsonResponse({"detail": detalle}, status=codigo)


def _token_valido(request) -> bool:
    auth = request.headers.get("Authorization", "")
    token = settings.SDPAY_API_TOKEN
    return bool(token) and auth.startswith("Bearer ") and hmac.compare_digest(auth[7:], token)


def api_view(metodo: str):
    """Método permitido + token Bearer + errores en JSON."""
    def deco(vista):
        @csrf_exempt  # API sin cookies: se autentica solo con el token
        @wraps(vista)
        def envuelta(request, *args, **kwargs):
            if request.method != metodo:
                return _error(f"Método no permitido, usa {metodo}.", 405)
            if not _token_valido(request):
                return _error("Token inválido o ausente: envía Authorization: Bearer <token>.", 401)
            return vista(request, *args, **kwargs)
        return envuelta
    return deco


def _leer_json(request) -> dict:
    try:
        datos = json.loads(request.body or b"{}")
    except (ValueError, UnicodeDecodeError) as e:
        raise ValueError("El cuerpo no es JSON válido.") from e
    if not isinstance(datos, dict):
        raise ValueError("El cuerpo debe ser un objeto JSON.")
    return datos


@api_view("GET")
def estado(request):
    return JsonResponse(parser.estado_configuracion())


@api_view("POST")
def escanear(request):
    if int(request.headers.get("Content-Length") or 0) > MAX_CUERPO:
        return _error("La imagen es demasiado grande (máximo 8 MB).", 413)
    try:
        if request.FILES.get("boleta"):
            imagen = request.FILES["boleta"].read()
        else:
            b64 = str(_leer_json(request).get("imagen_b64") or "").split(",")[-1]  # acepta data:image/...;base64,
            if not b64:
                return _error("Envía la imagen como archivo 'boleta' (multipart) o 'imagen_b64' (JSON).", 400)
            try:
                imagen = base64.b64decode(b64, validate=True)
            except (binascii.Error, ValueError):
                return _error("imagen_b64 no es base64 válido.", 400)
        return JsonResponse(parser.leer_boleta(imagen))
    except ValueError as e:  # imagen vacía, muy grande o formato no soportado; configuración inválida
        return _error(str(e), 422)
    except parser.LectorError as e:
        return _error(str(e), 502)


@api_view("POST")
def dividir_cuenta(request):
    """Divide la cuenta entre personas. Las unidades de $0 sin asignar se omiten (no cambian montos)."""
    try:
        datos = _leer_json(request)
        lineas = datos.get("lineas")
        if not isinstance(lineas, list) or not lineas:
            return _error("Falta 'lineas' (la lista que devuelve /escanear/).", 400)
        boleta = {
            "items": [{"descripcion": str(li["descripcion"])[:180], "cantidad": int(li["cantidad"]),
                       "precio_unitario": int(li["precio_unitario"]), "total_linea": int(li["total_linea"])}
                      for li in lineas],
            "descuento": int(datos.get("descuento_clp") or 0),
            "propina": int(datos.get("propina_clp") or 0),
        }
        if any(it["cantidad"] < 1 or it["total_linea"] < 0 for it in boleta["items"]) or boleta["descuento"] < 0 or boleta["propina"] < 0:
            return _error("Cantidades y montos deben ser positivos.", 422)
        asignacion = datos.get("asignacion")
        if not isinstance(asignacion, dict) or not asignacion:
            return _error("Falta 'asignacion': {id_unidad: [personas]}.", 400)
        asignacion = {str(k): [str(p).strip()[:60] for p in v if str(p).strip()] for k, v in asignacion.items() if isinstance(v, list)}
        # Unidades de $0 (acompañamientos) no se muestran: se asignan al primero para que no falten.
        alguien = next((ps[0] for ps in asignacion.values() if ps), None)
        for u in unidades(boleta):
            if u["precio"] == 0 and not asignacion.get(u["id"]) and alguien:
                asignacion[u["id"]] = [alguien]
        modo = datos.get("propina", "proporcional")
        if modo not in ("proporcional", "iguales", "sin"):
            return _error("propina debe ser 'proporcional', 'iguales' o 'sin'.", 422)
        r = dividir(boleta, asignacion, propina="iguales" if modo == "iguales" else "proporcional",
                    incluir_propina=modo != "sin")
        return JsonResponse(r)
    except (KeyError, TypeError) as e:
        return _error(f"Formato inválido en 'lineas': {e}", 400)
    except ValueError as e:
        return _error(str(e), 422)


# ─────────────────────────── Documentación (pública, sin datos sensibles) ───────────────────────────

@require_GET
def openapi_json(request):
    return HttpResponse(OPENAPI.read_bytes(), content_type="application/json; charset=utf-8")


SWAGGER_HTML = """<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>SD Pay · API de boletas</title>
  <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui.css" />
</head>
<body>
  <div id="swagger-ui"></div>
  <script src="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-bundle.js"></script>
  <script>
    window.ui = SwaggerUIBundle({ url: "%s", dom_id: "#swagger-ui", deepLinking: true });
  </script>
</body>
</html>"""


@require_GET
def docs(request):
    return HttpResponse(SWAGGER_HTML % reverse("boletas:api_openapi"))
