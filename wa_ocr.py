"""
wa_ocr.py - folio y estación del ticket OxxoGas desde la foto
=============================================================
Misma idea que `POST /tickets/ai-extraer-folio` de Field: una sola llamada a
Gemini con la imagen y el prompt que pide `FOLIO=... ESTACION=...`. El bot no
le pide esos datos a la persona si la foto los trae.

Nunca lanza: si no hay clave, si la IA falla o si no se lee nada, devuelve
vacíos y el flujo los pide a mano como respaldo.
"""
import io
import re

MODELO = "gemini-3.5-flash-lite"

PROMPT = (
    "Eres un lector de tickets de OxxoGas. "
    "Extrae el folio (número de 10-12 dígitos cerca de código de barras o "
    "etiqueta Folio/Ticket/Secuencia) "
    "y la estación (texto después de ESTACION/Estación/EST./SUCURSAL). "
    "Responde EXACTAMENTE en este formato, sin nada más:\n"
    "FOLIO=numero_o_vacio ESTACION=texto_o_vacio"
)


def _config():
    """(api_key, modelo) desde HUB_AIConfig; ('', '') si no hay."""
    try:
        import config_db
        cfg = config_db.load_db_config() or {}
        if not str(cfg.get("password") or "").strip():
            return "", ""
    except Exception:
        return "", ""
    try:
        from eccsa_db import get_connection
        conn = get_connection()
        cur = conn.cursor()
        try:
            cur.execute("SELECT ApiKey, Model FROM HUB_AIConfig WHERE Id = 1")
            fila = cur.fetchone()
        finally:
            try:
                cur.close()
            except Exception:
                pass
        if not fila:
            return "", ""
        return str(fila[0] or "").strip(), str(fila[1] or MODELO).strip()
    except Exception as exc:
        print(f"[wa_ocr] sin config de IA: {exc}")
        return "", ""


def _limpiar_folio(valor):
    texto = str(valor or "").strip()
    if not re.match(r"^\d{6,15}$", texto):
        m = re.search(r"\d{6,15}", texto)
        texto = m.group(0) if m else ""
    return texto


def extraer(datos_imagen):
    """
    Devuelve `{"folio": "", "estacion": ""}`. `datos_imagen` son los bytes de
    la foto (o una ruta local).
    """
    vacio = {"folio": "", "estacion": ""}
    api_key, modelo = _config()
    if not api_key:
        return vacio
    try:
        import wa_ia_uso
        if not wa_ia_uso.puede():
            print("[wa_ocr] tope diario de IA alcanzado; el folio se pide a mano")
            return vacio
        wa_ia_uso.registrar("gemini", "ocr")
    except Exception as exc:
        print(f"[wa_ocr] sin contador de IA: {exc}")
    try:
        import google.generativeai as genai
        import PIL.Image

        if isinstance(datos_imagen, (bytes, bytearray)):
            imagen = PIL.Image.open(io.BytesIO(bytes(datos_imagen)))
        else:
            imagen = PIL.Image.open(str(datos_imagen))
        genai.configure(api_key=api_key)
        modelo_ia = genai.GenerativeModel(modelo or MODELO)
        respuesta = modelo_ia.generate_content([PROMPT, imagen])
        texto = str(getattr(respuesta, "text", "") or "").strip()
        folio_m = re.search(r"FOLIO\s*=\s*(\S+)", texto, re.IGNORECASE)
        est_m = re.search(r"ESTACION\s*=\s*(.+)$", texto, re.IGNORECASE)
        folio = _limpiar_folio(folio_m.group(1)) if folio_m else ""
        if not folio:
            numero = re.search(r"\b(\d{10,12})\b", texto)
            folio = _limpiar_folio(numero.group(1)) if numero else ""
        estacion = est_m.group(1).strip() if est_m else ""
        if estacion.lower() in ("vacio", "vacío", "n/a", "ninguna"):
            estacion = ""
        return {"folio": folio, "estacion": estacion[:80]}
    except Exception as exc:
        print(f"[wa_ocr] no se pudo leer el ticket: {exc}")
        return vacio


# ═════════════════════════════════════════════════════════════════════════════
# ODÓMETRO
# ═════════════════════════════════════════════════════════════════════════════
# El kilometraje se captura escribiendo el número, pero en la calle lo natural
# es tomar una foto del tablero. La misma llamada a Gemini devuelve solo el
# número; si no se lee con confianza, se devuelve None y el bot lo pide a mano.

PROMPT_ODOMETRO = (
    "Eres un lector de tableros de automóvil (odómetro). "
    "Lee el número de kilómetros totales del tablero; ignora el parcial "
    "(trip), la velocidad y el cuentarrevoluciones. "
    "Responde EXACTAMENTE en este formato, sin nada más:\n"
    "ODOMETRO=<numero>\n"
    "El número va sin puntos, sin comas, sin espacios y sin la palabra km. "
    "Si no se puede leer con certeza, responde ODOMETRO=0"
)

ODOMETRO_MIN = 100
ODOMETRO_MAX = 2000000


def _limpiar_odometro(valor):
    """
    Entero del texto que devolvió la IA, o None.

    Quita puntos, comas, espacios y todo lo que no sea dígito, así que
    «179.679», «179,679 km» y «179679» dan lo mismo. Descarta decimales
    («179679.5» → 179679) porque un odómetro no los usa.
    """
    texto = str(valor or "").strip()
    if not texto:
        return None
    entero = re.split(r"[.,]\d{1,2}\s*(?:km)?\s*$", texto, maxsplit=1,
                      flags=re.IGNORECASE)[0]
    digitos = re.sub(r"\D", "", entero)
    if not digitos or len(digitos) > 7:
        return None
    try:
        numero = int(digitos)
    except ValueError:
        return None
    if ODOMETRO_MIN <= numero <= ODOMETRO_MAX:
        return numero
    return None


def extraer_odometro(datos_imagen):
    """
    Kilometraje leído de una foto del tablero, o None.

    `datos_imagen` son los bytes de la foto (o una ruta local). Nunca lanza:
    sin clave de IA, con el tope diario alcanzado, con una foto ilegible o si
    el número cae fuera del rango razonable (100 a 2,000,000 km), devuelve
    None y el flujo lo pide a mano.
    """
    api_key, modelo = _config()
    if not api_key:
        return None
    try:
        import wa_ia_uso
        if not wa_ia_uso.puede():
            print("[wa_ocr] tope diario de IA alcanzado; el odómetro se pide "
                  "a mano")
            return None
        wa_ia_uso.registrar("gemini", "ocr")
    except Exception as exc:
        print(f"[wa_ocr] sin contador de IA: {exc}")
    try:
        import google.generativeai as genai
        import PIL.Image

        if isinstance(datos_imagen, (bytes, bytearray)):
            imagen = PIL.Image.open(io.BytesIO(bytes(datos_imagen)))
        else:
            imagen = PIL.Image.open(str(datos_imagen))
        genai.configure(api_key=api_key)
        modelo_ia = genai.GenerativeModel(modelo or MODELO)
        respuesta = modelo_ia.generate_content([PROMPT_ODOMETRO, imagen])
        texto = str(getattr(respuesta, "text", "") or "").strip()
        m = re.search(r"ODOMETRO\s*=\s*([0-9.,\s]+)", texto, re.IGNORECASE)
        if m:
            return _limpiar_odometro(m.group(1))
        # Respaldo: un solo número razonable en la respuesta.
        numeros = re.findall(r"\b(\d[\d.,]{2,9})\b", texto)
        if len(numeros) == 1:
            return _limpiar_odometro(numeros[0])
        return None
    except Exception as exc:
        print(f"[wa_ocr] no se pudo leer el odómetro: {exc}")
        return None
