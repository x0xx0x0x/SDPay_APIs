"""Prepara la foto de la boleta antes de enviarla al LLM.

Las fotos de celular pesan de 1,5 a 18 MB (12–50 MP) y los iPhone las guardan en HEIC.
Gemini cobra lo mismo por imagen sin importar su tamaño (medido: 1.064 tokens a 768 px o a 12 MP),
así que achicar no pierde lectura y sí acelera el envío. Esta capa:

- Detecta el formato real por sus bytes (JPG, PNG, WEBP, HEIC/HEIF). RAW (DNG/ProRAW) se rechaza.
- Si la foto es grande, HEIC o viene rotada: corrige la rotación EXIF, la achica a LADO_MAX px
  y la guarda como JPEG de calidad JPEG_CALIDAD. Las fotos chicas y derechas pasan sin tocar.
- Al re-codificar se descartan los metadatos (EXIF con ubicación GPS, modelo del teléfono...).
"""
import io

from PIL import Image, ImageOps

try:  # HEIC/HEIF (iPhone): plugin opcional; sin él, HEIC se rechaza con un mensaje claro
    import pillow_heif

    pillow_heif.register_heif_opener()
    HEIC_OK = True
except ImportError:  # pragma: no cover
    HEIC_OK = False

MAX_BYTES = 25 * 1024 * 1024        # foto tal como sale del celular (estándar y alta resolución)
LADO_MAX = 2048                     # px del lado mayor que se envían al LLM
JPEG_CALIDAD = 85
PASA_SIN_TOCAR = 2 * 1024 * 1024    # fotos de hasta 2 MB, derechas y dentro de LADO_MAX se envían tal cual
MAX_MEGAPIXELES_SIN_JPEG = 50       # PNG/WEBP/HEIC enormes no se pueden decodificar por partes: se rechazan

Image.MAX_IMAGE_PIXELS = 210_000_000  # hasta sensores de 200 MP (los JPEG se decodifican reducidos)

_HEIC_MARCAS = {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"}


class FormatoNoSoportado(ValueError):
    pass


def formato(datos: bytes) -> str | None:
    """Formato real según los primeros bytes: 'jpeg', 'png', 'webp', 'heic', 'raw' o None."""
    if datos.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if datos.startswith(b"\x89PNG"):
        return "png"
    if datos[:4] == b"RIFF" and datos[8:12] == b"WEBP":
        return "webp"
    if datos[4:8] == b"ftyp" and datos[8:12] in _HEIC_MARCAS:
        return "heic"
    if datos[:4] in (b"II*\x00", b"MM\x00*"):  # TIFF: DNG / ProRAW / Expert RAW
        return "raw"
    return None


def preparar(datos: bytes) -> tuple[bytes, str, dict]:
    """Valida y normaliza la foto. Devuelve (bytes, mime, info) o lanza ValueError con un mensaje para el usuario."""
    if not datos:
        raise ValueError("El archivo de boleta está vacío.")
    if len(datos) > MAX_BYTES:
        raise ValueError(f"La foto pesa {len(datos) / 1024 / 1024:.1f} MB; el máximo es {MAX_BYTES // 1024 // 1024} MB. "
                         "Usa el modo de foto estándar de la cámara (no RAW ni máxima resolución).")
    fmt = formato(datos)
    if fmt == "raw":
        raise FormatoNoSoportado("Las fotos RAW (DNG, ProRAW) no se aceptan: usa el modo de foto estándar (JPG o HEIC).")
    if fmt is None:
        raise FormatoNoSoportado("Formato no soportado: usa JPG, PNG, WEBP o HEIC.")
    if fmt == "heic" and not HEIC_OK:  # pragma: no cover
        raise FormatoNoSoportado("Este servidor no acepta HEIC: envía la foto en JPG.")

    try:
        im = Image.open(io.BytesIO(datos))
        ancho, alto = im.size
        if fmt == "jpeg":
            im.draft("RGB", (LADO_MAX, LADO_MAX))  # decodifica reducido: poca memoria aunque sea de 200 MP
        elif ancho * alto > MAX_MEGAPIXELES_SIN_JPEG * 1_000_000:
            raise ValueError(f"La foto tiene {ancho * alto / 1e6:.0f} MP; usa el modo de foto estándar (hasta "
                             f"{MAX_MEGAPIXELES_SIN_JPEG} MP en PNG/WEBP/HEIC).")
        orientacion = im.getexif().get(0x0112, 1)
    except (OSError, Image.DecompressionBombError) as e:
        raise ValueError("No se pudo abrir la imagen: el archivo está dañado o no es una foto.") from e

    info = {"formato_original": fmt, "ancho_original": ancho, "alto_original": alto,
            "kb_original": round(len(datos) / 1024), "normalizada": False}
    if fmt != "heic" and len(datos) <= PASA_SIN_TOCAR and max(ancho, alto) <= LADO_MAX and orientacion == 1:
        info.update(ancho_enviado=ancho, alto_enviado=alto, kb_enviado=info["kb_original"])
        return datos, f"image/{fmt}", info

    im = ImageOps.exif_transpose(im)  # las fotos de celular guardan la rotación aparte
    if im.mode != "RGB":
        im = im.convert("RGB")
    im.thumbnail((LADO_MAX, LADO_MAX), Image.LANCZOS)
    salida = io.BytesIO()
    im.save(salida, "JPEG", quality=JPEG_CALIDAD, optimize=True)  # sin exif=: se descartan los metadatos
    out = salida.getvalue()
    info.update(normalizada=True, ancho_enviado=im.width, alto_enviado=im.height, kb_enviado=round(len(out) / 1024))
    return out, "image/jpeg", info
