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
