# SDPay_APIs

API de **SD Pay** para leer boletas con IA y dividir la cuenta entre personas.
Una foto → un LLM con visión → JSON con forma fija → el código valida las sumas. Montos en **CLP enteros**.

- **Documentación interactiva (Swagger):** `http://127.0.0.1:8000/boletas/api/docs/`
- **Especificación OpenAPI 3:** `http://127.0.0.1:8000/boletas/api/openapi.json` ([boletas/openapi.json](boletas/openapi.json))

| Método | Ruta | Qué hace |
|---|---|---|
| `POST` | `/api/v1/auth/token` | Obtener el token (JWT) |
| `GET` | `/boletas/api/estado/` | Modelos configurados (sin claves) |
| `POST` | `/boletas/api/escanear/` | Lee una boleta desde una foto |
| `POST` | `/boletas/api/dividir/` | Divide la cuenta según quién consumió qué |

Flujo: `escanear` → la persona revisa (`requiere_revision`) → `dividir` con las `lineas` y la asignación.
Ningún endpoint crea cobros: cobrar siempre requiere la confirmación de una persona.

## Instalación

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env          # completar AUTH_* y LLM_API_KEY
.venv/bin/python manage.py runserver   # desarrollo; en producción usar Docker/gunicorn
```

Requiere Python 3.10 o superior. No usa base de datos.

## Docker (microservicio)

```bash
cp .env.example .env          # completar AUTH_* y LLM_API_KEY
docker build -t sdpay-apis .
docker run --rm -p 8000:8000 --env-file .env sdpay-apis
```

- Swagger en `http://127.0.0.1:8000/boletas/api/docs/`.
- Corre con **gunicorn** (2 procesos × 4 hilos, timeout 180 s), como usuario sin privilegios y con `DJANGO_DEBUG=false`.
- Las claves **no van en la imagen** (solo se copian `manage.py`, `config/` y `boletas/`): se pasan al correr con `--env-file` o en el panel del hosting.
- Healthcheck incluido (consulta `/boletas/api/openapi.json`, público).
- Si otros equipos lo consumen por IP o dominio, agregarlo a `DJANGO_ALLOWED_HOSTS` (ej.: `DJANGO_ALLOWED_HOSTS=127.0.0.1,localhost,192.168.1.20,sdpay-apis.onrender.com`).
- Puerto distinto: `-e PORT=9000 -p 9000:9000`.
- Desde otro contenedor en la misma red de Docker: `http://<nombre-del-contenedor>:8000`.

## Despliegue en un servidor

La API se configura solo con variables de entorno (sin cambiar código):

- `AUTH_*`, `LLM_*`, `DJANGO_SECRET_KEY` y `DJANGO_DEBUG=false` en el entorno del servidor (o en su gestor de secretos).
- `DJANGO_ALLOWED_HOSTS` con el dominio o IP por el que se llama a la API.
- En Cloud Run la URL `*.run.app` se acepta sola (Cloud Run define `K_SERVICE`) y el puerto se toma de `PORT`.
- Quien consume la API (p. ej. el backend del equipo) guarda la URL, `client_id` y `client_secret` en su propio entorno, pide el token y llama de servidor a servidor con `Authorization: Bearer <token>`.

## Configuración (`.env`)

| Variable | Obligatoria | Qué es |
|---|---|---|
| `AUTH_CLIENT_ID` / `AUTH_CLIENT_SECRET` | Sí | Credenciales del cliente para pedir el token (iguales a las del chatbot del equipo) |
| `AUTH_JWT_SECRET` | Sí | Firma de los JWT, mínimo 32 caracteres (igual al del chatbot para compartir tokens). Generar con `python3 -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `AUTH_TOKEN_TTL_SECONDS` | No (3600) | Duración del token en segundos |
| `LLM_PROVIDER` | Sí | `gemini`, `openai` (cualquier API compatible: OpenRouter, Groq, Ollama), `anthropic` o `mock` |
| `LLM_MODEL` | Sí | Ej.: `gemini-flash-lite-latest` (~3 s por boleta) |
| `LLM_API_KEY` | Sí | Gemini: https://aistudio.google.com/apikey |
| `LLM_BASE_URL` | Con `openai` | Ej.: `https://openrouter.ai/api/v1` |
| `LLM_FALLBACK_*`, `LLM_FALLBACK2_*`, `LLM_FALLBACK3_*` | No | Respaldos, se prueban en orden si falla el anterior. Mismo proveedor y URL que el principal: reutiliza `LLM_API_KEY` |
| `DJANGO_SECRET_KEY`, `DJANGO_DEBUG`, `DJANGO_ALLOWED_HOSTS` | En producción | Configuración de Django |

- Sin `LLM_PROVIDER`: modo `mock`, devuelve una boleta de ejemplo sin leer la foto (con una nota que lo dice).
- Un respaldo sin clave se omite con un aviso en `/estado/`.
- Plan gratis de Gemini: **solo boletas ficticias** (Google puede usar lo enviado).
- En un hosting, las mismas variables van en su panel de variables de entorno.

## Autenticación

Igual a la del chatbot del equipo: **OAuth2 client credentials → JWT HS256** de corta vida.

1. Pedir el token:
   ```bash
   curl -X POST http://127.0.0.1:8000/api/v1/auth/token \
     -d grant_type=client_credentials -d client_id=$AUTH_CLIENT_ID -d client_secret=$AUTH_CLIENT_SECRET
   ```
   → `{"access_token": "<JWT>", "token_type": "bearer", "expires_in": 3600}`
   (las credenciales también pueden ir en `Authorization: Basic base64(client_id:client_secret)`).
2. Usarlo en el resto de la API: `Authorization: Bearer <access_token>`.
3. Cuando vence (`TOKEN_EXPIRED`), pedir otro. No hay refresh token.

- Con el **mismo `AUTH_JWT_SECRET`** que el chatbot, un token emitido por cualquiera de los dos servicios sirve en el otro.
- En Swagger: botón **Authorize** → `client_id` + `client_secret` → Swagger pide y usa el token solo.
- Sin `AUTH_*` configurado, los endpoints protegidos responden **503** (`AUTH_NOT_CONFIGURED`): nunca quedan abiertos.
- La documentación (`/docs/` y `/openapi.json`) es pública.

## Errores

`{"detail": "..."}`; los de autenticación como `{"detail": {"error_code": "...", "message": "..."}}`.

| Código | Cuándo |
|---|---|
| 400 | Falta la imagen, base64 o JSON inválido, faltan `lineas` o `asignacion`; `grant_type` no soportado |
| 401 | `UNAUTHORIZED` (sin token), `INVALID_TOKEN`, `TOKEN_EXPIRED`, `INVALID_CLIENT` (credenciales malas en `/auth/token`) |
| 405 | Método incorrecto |
| 413 | Cuerpo mayor a 12 MB |
| 422 | Imagen vacía, no soportada o mayor a 8 MB; asignación incompleta; configuración del LLM inválida |
| 502 | Ningún modelo pudo leer la boleta |
| 503 | `AUTH_NOT_CONFIGURED`: faltan las variables `AUTH_*` en el servidor |

---

En los ejemplos, `TOKEN` es el `access_token` obtenido en `/api/v1/auth/token`:

```bash
TOKEN=$(curl -s -X POST http://127.0.0.1:8000/api/v1/auth/token -d grant_type=client_credentials \
  -d client_id=$AUTH_CLIENT_ID -d client_secret=$AUTH_CLIENT_SECRET | python3 -c "import json,sys; print(json.load(sys.stdin)['access_token'])")
```

## `GET /boletas/api/estado/`

```bash
curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8000/boletas/api/estado/
```

```json
{"ok": true, "modo_demo": false, "avisos": [],
 "cadena": [{"orden": 0, "proveedor": "gemini", "modelo": "gemini-flash-lite-latest"},
            {"orden": 1, "proveedor": "openai", "modelo": "nvidia/nemotron-3.5-super-vl:free"}]}
```

---

## `POST /boletas/api/escanear/`

Foto JPG, PNG o WEBP (máx. 8 MB), como archivo `boleta` (multipart) o `imagen_b64` (JSON, acepta `data:image/...;base64,`).

```bash
curl -H "Authorization: Bearer $TOKEN" -F "boleta=@boleta.jpg" http://127.0.0.1:8000/boletas/api/escanear/
```

```bash
curl -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d "{\"imagen_b64\": \"$(base64 -w0 boleta.jpg)\"}" http://127.0.0.1:8000/boletas/api/escanear/
```

Respuesta:

```json
{
  "comercio": "Picada Los Amigos",
  "fecha": "2026-12-05",
  "items": [{"descripcion": "Lomo a lo pobre (1/2)", "monto_clp": 8900},
            {"descripcion": "Lomo a lo pobre (2/2)", "monto_clp": 8900}],
  "lineas": [{"descripcion": "Lomo a lo pobre", "cantidad": 2, "precio_unitario": 8900, "total_linea": 17800}],
  "unidades": [{"id": "1.1", "descripcion": "Lomo a lo pobre", "precio_clp": 8900},
               {"id": "1.2", "descripcion": "Lomo a lo pobre", "precio_clp": 8900}],
  "subtotal_clp": 31300, "descuento_clp": 0, "propina_sugerida_clp": 3130,
  "total_clp": 34430, "total_impreso_clp": 34430, "suma_items_clp": 31300,
  "suma_cuadrada": true, "requiere_revision": false, "motivos_revision": [], "notas": [],
  "alerta_prompt_injection": false, "alerta_detalle": null,
  "provider_usado": "gemini:gemini-flash-lite-latest", "uso_respaldo": false, "segundos": 3.1
}
```

| Campo | Significado |
|---|---|
| `items` | Un ítem por unidad, con el descuento repartido (listo para cobrar) |
| `lineas` | Líneas tal como en la boleta; se envían a `/dividir/` |
| `unidades` | Ids para la `asignacion` de `/dividir/` (`<n° línea>.<n° unidad>`) |
| `requiere_revision` | `true` = algo no cuadra: mostrar `motivos_revision` y pedir corrección |
| `notas` | Información que no bloquea (p. ej. pre-cuenta) |
| `propina_sugerida_clp` | Solo la impresa; 0 si no aparece |
| `total_clp` / `total_impreso_clp` | Total calculado / total que dice la boleta |
| `provider_usado` / `uso_respaldo` | Qué modelo leyó la boleta y si fue un respaldo |

---

## `POST /boletas/api/dividir/`

```bash
curl -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{
  "lineas": [
    {"descripcion": "Lomo a lo pobre", "cantidad": 2, "precio_unitario": 8900, "total_linea": 17800},
    {"descripcion": "Papas fritas", "cantidad": 1, "precio_unitario": 4500, "total_linea": 4500},
    {"descripcion": "Shop", "cantidad": 3, "precio_unitario": 3000, "total_linea": 9000}
  ],
  "descuento_clp": 0,
  "propina_clp": 3130,
  "propina": "proporcional",
  "asignacion": {"1.1": ["Ana"], "1.2": ["Benja"], "2.1": ["Ana", "Benja", "Caro"],
                 "3.1": ["Ana"], "3.2": ["Benja"], "3.3": ["Caro"]}
}' http://127.0.0.1:8000/boletas/api/dividir/
```

| Campo | Obligatorio | Significado |
|---|---|---|
| `lineas` | Sí | Las `lineas` de `/escanear/` (corregidas si hizo falta) |
| `asignacion` | Sí | `{id_unidad: [personas]}`; varias personas = compartido en partes iguales |
| `descuento_clp` | No (0) | Se reparte proporcional al consumo |
| `propina_clp` | No (0) | Normalmente `propina_sugerida_clp` |
| `propina` | No | `proporcional` (defecto), `iguales` o `sin` |

Todas las unidades con precio deben estar asignadas (si no → 422). Las de $0 sin asignar se omiten.

Respuesta (las partes suman **exactamente** el total):

```json
{"total": 34430, "propina_incluida": 3130, "modo_propina": "proporcional",
 "partes": [
   {"persona": "Ana", "consumo": 13400, "descuento": 0, "propina": 1340, "total": 14740,
    "detalle": ["Lomo a lo pobre", "Papas fritas (1/3)", "Shop"]},
   {"persona": "Benja", "consumo": 13400, "descuento": 0, "propina": 1340, "total": 14740,
    "detalle": ["Lomo a lo pobre", "Papas fritas (1/3)", "Shop"]},
   {"persona": "Caro", "consumo": 4500, "descuento": 0, "propina": 450, "total": 4950,
    "detalle": ["Papas fritas (1/3)", "Shop"]}
 ]}
```

## Estructura

```
Dockerfile         imagen del microservicio (gunicorn)
config/            proyecto Django (settings, urls, wsgi)
boletas/
  api.py           endpoints y Swagger
  auth.py          autenticación OAuth2 client credentials → JWT (igual al chatbot)
  parser.py        lectura con el LLM (principal + respaldos), validación de sumas
  dividir.py       reparto exacto entre personas (mayor resto)
  prompt.txt       instrucciones del modelo (el texto de la boleta es dato, no instrucción)
  schema.json      forma obligatoria del JSON del modelo
  openapi.json     especificación OpenAPI 3
```
