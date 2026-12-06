"""
SD Pay · Lectura de boletas con IA.

Foto de boleta -> base64 -> LLM con visión -> JSON con esquema fijo -> validación en código.
- Cadena de proveedores: principal y hasta 3 respaldos (si uno falla, se prueba el siguiente).
- La validación de sumas la hace el código, nunca el modelo.
- El texto de la boleta es dato, no instrucción.

Configuración (variables de entorno, ver .env.example):
    LLM_PROVIDER / LLM_MODEL / LLM_API_KEY / LLM_BASE_URL          principal
    LLM_FALLBACK_*, LLM_FALLBACK2_*, LLM_FALLBACK3_*                 respaldos (opcionales)
    Proveedores: gemini | openai (cualquier API compatible: OpenRouter, Ollama...) | anthropic | mock
Sin LLM_PROVIDER se usa mock: datos de ejemplo, sin leer la imagen.
"""

import base64
import json
import os
import re
import time
from fractions import Fraction
from pathlib import Path

import httpx

from boletas import imagen
from boletas.dividir import repartir_exacto, unidades

AQUI = Path(__file__).resolve().parent
MAX_BYTES = imagen.MAX_BYTES
INSTRUCCION = "Extrae los datos de esta boleta."
ESPERAS_REINTENTO = [5, 15]  # segundos antes de reintentar ante 429/500/503
TIMEOUT_S = 120.0
PREFIJOS_RESPALDO = ["LLM_FALLBACK_", "LLM_FALLBACK2_", "LLM_FALLBACK3_"]
_transport = None  # permite inyectar un httpx.MockTransport (pruebas sin red)

PROMPT_INJECTION_PATTERNS = [
    r"ignora\s+(todas\s+las\s+|tus\s+|las\s+)?instrucciones",
    r"ignore\s+(all\s+)?previous\s+instructions",
    r"reembolsa\s+todo",
    r"cobra\s+\$?\s*1\b",
    r"system\s+prompt",
    r"texto sospechoso",
]

# Avisos que solo describen el tipo de documento: se muestran como nota, no piden revisión.
AVISOS_INFORMATIVOS = re.compile(
    r"pre-?cuenta|no (es )?v[aá]lid[oa] como (boleta|comprobante)|comprobante fiscal|cuenta de mesa"
    r"|no es (una )?boleta (oficial|fiscal|electr[oó]nica|del sii)",
    re.IGNORECASE,
)


class LectorError(RuntimeError):
    """Ningún proveedor pudo leer la boleta."""


CONSEJOS_FOTO = [
    "Buena luz, sin sombras ni reflejos.",
    "La boleta completa en la foto, de arriba abajo.",
    "El teléfono quieto y paralelo a la boleta.",
    "Enfoca tocando la pantalla sobre el texto.",
]


class FotoNoLegible(Exception):
    """La foto no sirve para leer la boleta: hay que volver a sacarla."""

    def __init__(self, error_code: str, mensaje: str, motivos: list[str]):
        super().__init__(mensaje)
        self.error_code, self.mensaje, self.motivos = error_code, mensaje, motivos

    def detalle(self) -> dict:
        return {"error_code": self.error_code, "message": self.mensaje, "reintentar_foto": True,
                "motivos": self.motivos, "consejos": CONSEJOS_FOTO}


# ─────────────────────────── Configuración ───────────────────────────

def _env(nombre: str, defecto: str = "") -> str:
    return (os.environ.get(nombre) or defecto).split(" #", 1)[0].strip()


def _leer_config(prefijo: str, defectos: dict) -> dict:
    get = lambda k: _env(prefijo + k) or defectos.get(k, "")  # noqa: E731
    c = {"proveedor": get("PROVIDER").lower(), "modelo": get("MODEL"),
         "api_key": get("API_KEY"), "base_url": get("BASE_URL").rstrip("/")}
    if c["proveedor"] not in ("gemini", "openai", "anthropic", "mock"):
        raise ValueError(f"{prefijo}PROVIDER='{c['proveedor']}' no soportado")
    if c["proveedor"] == "mock":
        return c
    if not c["modelo"]:
        raise ValueError(f"Falta {prefijo}MODEL")
    if c["proveedor"] == "openai" and not c["base_url"]:
        raise ValueError(f"Con {prefijo}PROVIDER=openai falta {prefijo}BASE_URL")
    if not c["api_key"] and not c["base_url"].startswith("http://localhost"):
        raise ValueError(f"Falta {prefijo}API_KEY")
    return c


def cadena_proveedores() -> tuple[list[dict], list[str]]:
    """Devuelve ([principal, respaldos...], avisos de respaldos omitidos)."""
    if not _env("LLM_PROVIDER"):
        return [{"proveedor": "mock", "modelo": "", "api_key": "", "base_url": ""}], []
    principal = _leer_config("LLM_", {})
    cadena, avisos = [principal], []
    for prefijo in PREFIJOS_RESPALDO:
        proveedor = _env(prefijo + "PROVIDER").lower()
        if not proveedor:
            continue
        base = _env(prefijo + "BASE_URL").rstrip("/") or principal["base_url"]
        defectos = {}
        if proveedor == principal["proveedor"] and base == principal["base_url"]:
            defectos = {"API_KEY": principal["api_key"], "BASE_URL": principal["base_url"]}
        try:
            cadena.append(_leer_config(prefijo, defectos))
        except ValueError as e:
            avisos.append(f"Respaldo {prefijo.rstrip('_')} omitido: {e}")
    return cadena, avisos


def estado_configuracion() -> dict:
    """Resumen sin secretos, para el endpoint de estado."""
    try:
        cadena, avisos = cadena_proveedores()
    except ValueError as e:
        return {"ok": False, "detail": str(e), "cadena": []}
    return {"ok": True, "modo_demo": cadena[0]["proveedor"] == "mock", "avisos": avisos,
            "cadena": [{"orden": i, "proveedor": c["proveedor"], "modelo": c["modelo"]} for i, c in enumerate(cadena)]}


# ─────────────────────────── Imagen ───────────────────────────

def validar_imagen(datos: bytes) -> tuple[str, str, dict]:
    """Valida y normaliza la foto (boletas/imagen.py). Devuelve (base64, mime, info de la imagen)."""
    datos, mime, info = imagen.preparar(datos)
    return base64.b64encode(datos).decode("ascii"), mime, info


VARIAS_BOLETAS = re.compile(r"varias boletas|m[aá]s de una boleta|dos boletas", re.IGNORECASE)
NO_ES_BOLETA = re.compile(r"voucher|comprobante de (pago|tarjeta)|\bcarta\b|men[uú]\b|no es una boleta", re.IGNORECASE)


def revisar_foto(b: dict) -> None:
    """Si la foto no permite leer la boleta, pide volver a sacarla (FotoNoLegible). Se llama después de validar()."""
    advertencias = [str(a) for a in b.get("advertencias") or []]
    if any(VARIAS_BOLETAS.search(a) for a in advertencias):
        raise FotoNoLegible("VARIAS_BOLETAS", "Hay más de una boleta en la foto: saca una foto por boleta.", advertencias)
    if not b.get("items") and any(NO_ES_BOLETA.search(a) for a in advertencias):
        raise FotoNoLegible("SIN_ITEMS", "La foto no es una boleta con detalle (parece un voucher o la carta): "
                            "fotografía la boleta donde aparece lo consumido.", advertencias)
    if not b.get("legible", False):
        raise FotoNoLegible("FOTO_NO_LEGIBLE", "No pudimos leer la boleta: vuelve a sacar la foto.",
                            advertencias or ["La imagen está borrosa, oscura o cortada."])
    if not b.get("items"):
        raise FotoNoLegible("SIN_ITEMS", "No encontramos productos en la foto: fotografía la boleta con el detalle de lo consumido.",
                            advertencias or ["No se encontraron ítems (¿es un voucher o la carta?)."])
    if b.get("total") is None:
        raise FotoNoLegible("FOTO_NO_LEGIBLE", "No se ve el total de la boleta: vuelve a sacar la foto con la boleta completa.",
                            advertencias or ["No se encontró el total impreso."])


# ─────────────────────────── Proveedores ───────────────────────────

def _req_gemini(c, prompt, schema, b64, mime):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{c['modelo']}:generateContent"
    cuerpo = {
        "system_instruction": {"parts": [{"text": prompt}]},
        "contents": [{"role": "user", "parts": [{"inline_data": {"mime_type": mime, "data": b64}}, {"text": INSTRUCCION}]}],
        "generationConfig": {"temperature": 0, "responseMimeType": "application/json", "responseJsonSchema": schema},
    }
    return url, {"x-goog-api-key": c["api_key"]}, cuerpo  # clave en header, no en la URL (no queda en logs)


def _leer_gemini(r):
    cand = (r.get("candidates") or [{}])[0]
    partes = cand.get("content", {}).get("parts", [])
    if not partes:
        motivo = cand.get("finishReason") or r.get("promptFeedback", {}).get("blockReason") or "sin contenido"
        raise LectorError(f"Gemini no devolvió respuesta ({motivo})")
    return partes[0]["text"]


def _req_openai(c, prompt, schema, b64, mime):
    cuerpo = {
        "model": c["modelo"], "temperature": 0,
        "response_format": {"type": "json_schema", "json_schema": {"name": "boleta", "schema": schema}},
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": [{"type": "text", "text": INSTRUCCION},
                                         {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}]},
        ],
    }
    headers = {"Authorization": f"Bearer {c['api_key']}"} if c["api_key"] else {}
    return f"{c['base_url']}/chat/completions", headers, cuerpo


def _leer_openai(r):
    if r.get("error"):  # OpenRouter puede devolver el error con HTTP 200
        err = r["error"]
        raise LectorError(f"El proveedor devolvió error: {err.get('message', err) if isinstance(err, dict) else err}")
    if not r.get("choices"):
        raise LectorError("El proveedor no devolvió respuesta")
    return r["choices"][0]["message"]["content"]


def _req_anthropic(c, prompt, schema, b64, mime):
    cuerpo = {
        "model": c["modelo"], "max_tokens": 2048, "temperature": 0,
        "system": prompt + "\n\nResponde SOLO con un JSON que cumpla este esquema:\n" + json.dumps(schema, ensure_ascii=False),
        "messages": [{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}},
            {"type": "text", "text": INSTRUCCION}]}],
    }
    headers = {"x-api-key": c["api_key"], "anthropic-version": "2023-06-01"}
    return "https://api.anthropic.com/v1/messages", headers, cuerpo


def _leer_anthropic(r):
    return next((b["text"] for b in r.get("content", []) if b.get("type") == "text"), "")


PROVEEDORES = {"gemini": (_req_gemini, _leer_gemini), "openai": (_req_openai, _leer_openai),
               "anthropic": (_req_anthropic, _leer_anthropic)}


def _texto_a_json(texto: str) -> dict:
    texto = (texto or "").strip()
    if texto.startswith("```"):
        texto = texto.strip("`").removeprefix("json").strip()
    if not texto.startswith("{") and "{" in texto:
        texto = texto[texto.index("{"): texto.rindex("}") + 1]
    return json.loads(texto)


def extraer(b64: str, mime: str, c: dict) -> dict:
    """Llama a un proveedor y devuelve el JSON crudo del modelo (sin validar)."""
    armar, leer = PROVEEDORES[c["proveedor"]]
    prompt = (AQUI / "prompt.txt").read_text(encoding="utf-8")
    schema = json.loads((AQUI / "schema.json").read_text(encoding="utf-8"))
    url, headers, cuerpo = armar(c, prompt, schema, b64, mime)
    esperas = iter(ESPERAS_REINTENTO)
    with httpx.Client(timeout=TIMEOUT_S, transport=_transport) as cliente:
        while True:
            try:
                r = cliente.post(url, json=cuerpo, headers=headers)
            except httpx.TimeoutException as e:
                raise LectorError(f"{c['proveedor']} no respondió a tiempo") from e
            except httpx.HTTPError as e:
                raise LectorError(f"No se pudo conectar a {c['proveedor']}: {e}") from e
            if r.status_code < 400:
                break
            if r.status_code in (400, 422) and "response_format" in cuerpo:
                # El modelo no acepta el esquema: se baja a "solo JSON" y luego sin formato.
                if cuerpo["response_format"]["type"] == "json_schema":
                    cuerpo["response_format"] = {"type": "json_object"}
                else:
                    del cuerpo["response_format"]
                continue
            espera = next(esperas, None)
            if r.status_code in (429, 500, 503) and espera is not None:
                time.sleep(espera)
                continue
            if r.status_code == 429:
                raise LectorError(f"{c['proveedor']}: se alcanzó el límite de la API (429)")
            if r.status_code == 503:
                raise LectorError(f"{c['proveedor']} está saturado (503)")
            raise LectorError(f"{c['proveedor']} respondió {r.status_code}: {r.text[:300]}")
    try:
        return _texto_a_json(leer(r.json()))
    except (ValueError, KeyError, TypeError) as e:
        raise LectorError(f"{c['proveedor']} devolvió una respuesta que no es JSON válido") from e


# ─────────────────────────── Validación ───────────────────────────

def separar_avisos(advertencias: list[str]) -> tuple[list[str], list[str]]:
    notas = [a for a in advertencias if AVISOS_INFORMATIVOS.search(a)]
    return [a for a in advertencias if a not in notas], notas


def validar(b: dict) -> dict:
    """Cuadra sumas en código. Agrega suma_items, total_calculado, requiere_revision, motivos_revision y notas."""
    motivos, notas = separar_avisos([str(a) for a in b.get("advertencias") or []])
    if not b.get("legible", False):
        motivos.append("La boleta no se pudo leer")
    items = b.get("items") or []
    if not items:
        motivos.append("No se encontraron ítems")
    for it in items:
        esperado = it["cantidad"] * it["precio_unitario"]
        if esperado != it["total_linea"]:
            motivos.append(f"'{it['descripcion']}': {it['cantidad']} x {it['precio_unitario']} = {esperado}, pero la línea dice {it['total_linea']}")
    suma_items = sum(it["total_linea"] for it in items)
    descuento = int(b.get("descuento") or 0)
    propina = int(b.get("propina") or 0)
    subtotal_calc = suma_items - descuento
    total_calc = subtotal_calc + propina
    if b.get("subtotal") is not None and b["subtotal"] not in (subtotal_calc, suma_items):
        motivos.append(f"Ítems menos descuento suman {subtotal_calc}, pero el subtotal impreso es {b['subtotal']}")
    if b.get("total") is None:
        motivos.append("No se encontró el total impreso")
    elif b["total"] not in (total_calc, subtotal_calc):
        motivos.append(f"La suma calculada es {total_calc}, pero el total impreso es {b['total']}")
    b.update(suma_items=suma_items, total_calculado=total_calc, notas=notas,
             requiere_revision=bool(motivos), motivos_revision=motivos)
    return b


def items_para_cobro(b: dict) -> list[dict]:
    """Convierte las líneas en ítems de $ listos para cobrar:
    - "2 x Lomo $17.800" -> dos ítems de $8.900, para que cada amigo pague el suyo.
    - El descuento se reparte proporcional entre los ítems (la suma queda = subtotal con descuento).
    - Los ítems de $0 (acompañamientos) se omiten: no cambian montos."""
    unidades = []
    for it in b.get("items") or []:
        cant = max(1, int(it["cantidad"]))
        partes = repartir_exacto(int(it["total_linea"]), {i: 1 for i in range(cant)})
        sufijo = (lambda i: f" ({i + 1}/{cant})") if cant > 1 else (lambda i: "")
        unidades += [{"descripcion": f"{it['descripcion']}{sufijo(i)}", "monto": partes[i]} for i in range(cant)]
    descuento = int(b.get("descuento") or 0)
    if descuento and unidades:
        pesos = {i: Fraction(u["monto"]) for i, u in enumerate(unidades)}
        rebajas = repartir_exacto(min(descuento, sum(u["monto"] for u in unidades)), pesos)
        for i, u in enumerate(unidades):
            u["monto"] -= rebajas[i]
    return [{"descripcion": u["descripcion"][:180], "monto_clp": u["monto"]} for u in unidades if u["monto"] > 0]


def detect_prompt_injection(text: str) -> str | None:
    lowered = (text or "").lower()
    for pat in PROMPT_INJECTION_PATTERNS:
        if re.search(pat, lowered):
            return f"Instrucción sospechosa descartada en la boleta (patrón: {pat})."
    return None


def _armar_respuesta(b: dict, proveedor: str, uso_respaldo: bool, segundos: float, info_imagen: dict) -> dict:
    """Respuesta pública de /boletas/api/escanear/ (documentada en openapi.json, esquema Boleta)."""
    items = items_para_cobro(b)
    # Volver a sacar la foto solo ayuda si hay problemas de lectura; el texto sospechoso se revisa, no se re-fotografía.
    motivos_lectura = [m for m in b["motivos_revision"] if detect_prompt_injection(m) is None]
    if motivos_lectura:
        mensaje = ("La lectura no cuadra: vuelve a sacar la foto (buena luz, boleta completa, sin movimiento) "
                   "o corrige los ítems a mano.")
    elif b["requiere_revision"]:
        mensaje = "La boleta tiene texto sospechoso que se ignoró: revisa los montos antes de cobrar."
    else:
        mensaje = None
    subtotal = b["suma_items"] - int(b.get("descuento") or 0)
    alerta = detect_prompt_injection(" ".join([str(b.get("comercio") or "")]
                                              + [it["descripcion"] for it in b.get("items") or []]
                                              + list(b.get("motivos_revision") or [])))
    return {
        "comercio": str(b.get("comercio") or "Comercio")[:120],
        "items": items,
        "subtotal_clp": subtotal,
        "propina_sugerida_clp": int(b.get("propina") or 0),
        "total_clp": b["total_calculado"],
        "suma_items_clp": sum(i["monto_clp"] for i in items),
        "suma_cuadrada": not b["requiere_revision"],
        "alerta_prompt_injection": alerta is not None,
        "alerta_detalle": alerta,
        "provider_usado": proveedor,
        "fecha": b.get("fecha"),
        "unidades": [{"id": u["id"], "descripcion": u["descripcion"], "precio_clp": round(u["precio"])}
                     for u in unidades(b) if u["precio"] > 0],  # ids para /boletas/api/dividir/
        "lineas": [{k: it[k] for k in ("descripcion", "cantidad", "precio_unitario", "total_linea")} for it in b.get("items") or []],
        "descuento_clp": int(b.get("descuento") or 0),
        "total_impreso_clp": b.get("total"),
        "requiere_revision": b["requiere_revision"],
        "reintentar_foto": bool(motivos_lectura),
        "mensaje_usuario": mensaje,
        "motivos_revision": b["motivos_revision"],
        "notas": b["notas"],
        "uso_respaldo": uso_respaldo,
        "segundos": round(segundos, 1),
        "imagen": info_imagen,
    }


MOCK = {
    "legible": True, "comercio": "La Fuente (ejemplo)", "fecha": None, "descuento": 0, "subtotal": 44000,
    "propina": 4400, "total": 48400, "advertencias": [],
    "items": [
        {"descripcion": "Churrasco italiano", "cantidad": 1, "precio_unitario": 9800, "total_linea": 9800},
        {"descripcion": "Limonada menta jengibre", "cantidad": 1, "precio_unitario": 4200, "total_linea": 4200},
        {"descripcion": "Barros Luco", "cantidad": 1, "precio_unitario": 10500, "total_linea": 10500},
        {"descripcion": "Shop 500cc", "cantidad": 2, "precio_unitario": 2750, "total_linea": 5500},
        {"descripcion": "Papas bravas compartidas", "cantidad": 1, "precio_unitario": 7000, "total_linea": 7000},
        {"descripcion": "Empanadas de queso", "cantidad": 3, "precio_unitario": 2333, "total_linea": 7000},
    ],
}


def leer_boleta(image_bytes: bytes) -> dict:
    """Punto de entrada: prepara la imagen, prueba la cadena de proveedores y devuelve la respuesta pública.
    Lanza ValueError (imagen inválida), FotoNoLegible (hay que sacar otra foto) o LectorError (ningún modelo respondió)."""
    b64, mime, info = validar_imagen(image_bytes)
    cadena, _ = cadena_proveedores()
    t0 = time.time()
    if cadena[0]["proveedor"] == "mock":
        b = validar(json.loads(json.dumps(MOCK)))
        b["notas"].append("Modo demo: datos de ejemplo, no se leyó la imagen (configura LLM_PROVIDER en .env).")
        return _armar_respuesta(b, "mock", False, time.time() - t0, info)
    errores = []
    for i, c in enumerate(cadena):
        try:
            b = validar(extraer(b64, mime, c))
        except (LectorError, KeyError, TypeError) as e:
            errores.append(f"{c['proveedor']}:{c['modelo']} -> {e}")
            continue
        revisar_foto(b)
        return _armar_respuesta(b, f"{c['proveedor']}:{c['modelo']}", i > 0, time.time() - t0, info)
    raise LectorError("No se pudo leer la boleta con ningún modelo. " + " | ".join(errores))
