"""
wa_impresion.py — imprimir PDFs en la impresora Canon de la oficina
===================================================================

El bot de WhatsApp recibe un PDF (por adjunto) y, cuando el usuario dice
"imprímemelo" (o similar), lo envía a la impresora Canon de la oficina
por red (raw socket, puerto 9100).

Flujo:
  1. El usuario envía un PDF (con o sin caption de impresión).
  2. El webhook lo descarga con wa_adjuntos.recibir() y lo guarda en disco.
  3. Si el caption contiene "imprimir"/"imprímemelo"/etc., se imprime
     inmediatamente.
  4. Si el usuario envía "imprímemelo" como mensaje separado, se busca el
     último PDF no usado del chat y se imprime.

Método de impresión (probado 2026-12-15):
  - Convertir PDF → PCL con Ghostscript (gs -sDEVICE=pxlmono)
  - Agregar PJL header/footer
  - Enviar por raw socket (puerto 9100) a la impresora Canon

La impresora Canon i-SENSYS MF420 series NO soporta PDF directo ni PostScript
por raw socket. Se necesita conversión a PCL.

Contrato:

    es_intencion_imprimir(texto) -> bool
    imprimir(ruta_pdf, ip=None, puerto=None, timeout=60) -> dict
    ultimo_pdf(chat_id, conn=None) -> dict | None
    registrar_impresion(chat_id, id_usuario, nombre, ok, error, conn=None) -> None

`imprimir` devuelve:
    {"ok": True}  o  {"ok": False, "error": "..."}

Nunca lanza: cualquier error se devuelve en el dict.
"""
import os
import socket
import subprocess
import tempfile

from tz_mx import now_mx

# Palabras clave que indican intención de imprimir
PALABRAS_IMPRIMIR = (
    "imprimir", "imprime", "imprimelo", "imprimeme", "imprímemelo",
    "imprímelo", "imprimirlo", "print", "impresion", "impresión",
    "sácalo", "sacalo", "sácame", "sacame",
)

IMPRESORA_IP_DEFAULT = "10.188.141.28"
IMPRESORA_PUERTO_DEFAULT = 9100
TIMEOUT_DEFAULT = 60
MAX_PDF_BYTES = 50 * 1024 * 1024  # 50 MB


def _log(mensaje):
    print(f"[wa_impresion] {mensaje}", flush=True)


def _config_impresora(conn=None):
    """Lee IP y puerto de la impresora desde HUB_Config. Fallback a defaults."""
    ip = IMPRESORA_IP_DEFAULT
    puerto = IMPRESORA_PUERTO_DEFAULT
    try:
        conexion = None
        if conn is not None:
            conexion = conn
        else:
            import eccsa_db
            conexion = eccsa_db.get_connection()
        with conexion.cursor() as cur:
            cur.execute(
                "SELECT Clave, Valor FROM HUB_Config "
                "WHERE Clave IN ('impresora_ip', 'impresora_puerto')")
            for row in cur.fetchall():
                clave = str(row[0] or "").strip().lower()
                valor = str(row[1] or "").strip()
                if clave == "impresora_ip" and valor:
                    ip = valor
                elif clave == "impresora_puerto" and valor:
                    try:
                        puerto = int(valor)
                    except ValueError:
                        pass
    except Exception as exc:
        _log(f"no se pudo leer config de impresora: {exc}")
    return ip, puerto


def es_intencion_imprimir(texto):
    """Detecta si el texto indica intención de imprimir."""
    if not texto:
        return False
    t = str(texto).lower().strip()
    # Normalizar acentos
    import unicodedata
    t = unicodedata.normalize("NFD", t)
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    for palabra in PALABRAS_IMPRIMIR:
        p = unicodedata.normalize("NFD", palabra)
        p = "".join(c for c in p if unicodedata.category(c) != "Mn")
        if p in t:
            return True
    return False


def _convertir_a_pcl(ruta_pdf):
    """Convierte un PDF a PCL (pxlmono) usando Ghostscript.
    Devuelve la ruta del archivo PCL o None si falla."""
    pcl_path = ruta_pdf + ".pcl"
    try:
        result = subprocess.run(
            ["gs", "-dNOPAUSE", "-dBATCH", "-dQUIET",
             "-sDEVICE=pxlmono", "-sOutputFile=" + pcl_path, ruta_pdf],
            capture_output=True, text=True, timeout=120,
        )
        if result.returncode != 0:
            _log(f"Ghostscript falló (rc={result.returncode}): {result.stderr[:200]}")
            _limpiar(pcl_path)
            return None
        if not os.path.exists(pcl_path) or os.path.getsize(pcl_path) == 0:
            _log("Ghostscript no generó archivo PCL")
            _limpiar(pcl_path)
            return None
        return pcl_path
    except FileNotFoundError:
        _log("Ghostscript no está instalado (gs no encontrado)")
        return None
    except subprocess.TimeoutExpired:
        _log("Ghostscript tardó demasiado")
        _limpiar(pcl_path)
        return None
    except Exception as exc:
        _log(f"error al convertir a PCL: {exc}")
        _limpiar(pcl_path)
        return None


def _enviar_raw_socket(data, ip, puerto, timeout):
    """Envía bytes por raw socket (puerto 9100) a la impresora.
    Devuelve (ok, error)."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        sock.connect((ip, puerto))
        # Enviar en chunks para no saturar el buffer
        chunk_size = 65536
        offset = 0
        while offset < len(data):
            chunk = data[offset:offset + chunk_size]
            sock.sendall(chunk)
            offset += len(chunk)
        sock.close()
        return True, None
    except socket.timeout:
        return False, "Timeout al conectar con la impresora"
    except ConnectionRefusedError:
        return False, "La impresora rechazó la conexión (¿está encendida?)"
    except OSError as exc:
        return False, f"Error de red: {exc}"
    except Exception as exc:
        return False, str(exc)


def imprimir(ruta_pdf, ip=None, puerto=None, timeout=TIMEOUT_DEFAULT, conn=None):
    """
    Imprime un PDF en la impresora Canon de la oficina.

    1. Lee el PDF de disco
    2. Convierte a PCL con Ghostscript
    3. Agrega PJL header/footer
    4. Envía por raw socket (puerto 9100)

    Devuelve {"ok": True} o {"ok": False, "error": "..."}.
    Nunca lanza.
    """
    try:
        if not ruta_pdf or not os.path.exists(ruta_pdf):
            return {"ok": False, "error": "Archivo PDF no encontrado"}

        size = os.path.getsize(ruta_pdf)
        if size == 0:
            return {"ok": False, "error": "El archivo PDF está vacío"}
        if size > MAX_PDF_BYTES:
            return {"ok": False, "error": "El PDF es demasiado grande (máx 50 MB)"}

        if ip is None or puerto is None:
            cfg_ip, cfg_puerto = _config_impresora(conn)
            if ip is None:
                ip = cfg_ip
            if puerto is None:
                puerto = cfg_puerto

        _log(f"imprimiendo {ruta_pdf} ({size} bytes) en {ip}:{puerto}")

        # 1. Convertir PDF -> PCL
        pcl_path = _convertir_a_pcl(ruta_pdf)
        if not pcl_path:
            return {"ok": False, "error": "No se pudo convertir el PDF a formato de impresión"}

        try:
            with open(pcl_path, "rb") as f:
                pcl_bytes = f.read()
        except Exception as exc:
            _limpiar(pcl_path)
            return {"ok": False, "error": f"No se pudo leer el archivo PCL: {exc}"}

        # 2. Agregar PJL header/footer
        pjl_header = b'\x1b%-12345X@PJL JOB NAME="WhatsApp Print"\n@PJL ENTER LANGUAGE=PCL\n'
        pjl_footer = b'\x1b%-12345X@PJL EOJ\n\x1b%-12345X'
        data = pjl_header + pcl_bytes + pjl_footer

        # 3. Enviar por raw socket
        ok, error = _enviar_raw_socket(data, ip, puerto, timeout)
        _limpiar(pcl_path)

        if ok:
            _log(f"impresión exitosa: {ruta_pdf}")
            return {"ok": True}
        else:
            _log(f"error al imprimir: {error}")
            return {"ok": False, "error": error}
    except Exception as exc:
        _log(f"error inesperado al imprimir: {exc}")
        return {"ok": False, "error": str(exc)}


def ultimo_pdf(chat_id, conn=None):
    """Busca el PDF más reciente no usado del chat en HUB_BotAdjuntos.
    Devuelve dict con id, ruta, nombre o None."""
    try:
        conexion = None
        if conn is not None:
            conexion = conn
        else:
            import eccsa_db
            conexion = eccsa_db.get_connection()
        with conexion.cursor() as cur:
            cur.execute(
                "SELECT TOP 1 Id, Ruta, Nombre, MimeType "
                "FROM HUB_BotAdjuntos "
                "WHERE ChatId = %s AND MimeType = 'application/pdf' "
                "AND Usado = 0 "
                "ORDER BY Id DESC",
                (str(chat_id),))
            row = cur.fetchone()
            if not row:
                return None
            return {
                "id": row[0],
                "ruta": row[1],
                "nombre": row[2],
                "mime": row[3],
            }
    except Exception as exc:
        _log(f"error al buscar ultimo PDF: {exc}")
        return None


def registrar_impresion(chat_id, id_usuario, nombre, ok, error=None, conn=None):
    """Registra la impresión en HUB_BotAcciones para auditoría. Nunca lanza."""
    try:
        conexion = None
        if conn is not None:
            conexion = conn
        else:
            import eccsa_db
            conexion = eccsa_db.get_connection()
        import json
        datos = json.dumps({
            "archivo": nombre,
            "ok": ok,
            "error": error,
        })
        with conexion.cursor() as cur:
            cur.execute(
                "INSERT INTO HUB_BotAcciones "
                "(ChatId, IdUsuario, Accion, Paso, Datos, Creado, Actualizado) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (str(chat_id), id_usuario, "impresion",
                 "hecho" if ok else "error", datos,
                 now_mx(), now_mx()))
        conexion.commit()
    except Exception as exc:
        _log(f"no se pudo registrar la impresion: {exc}")


def _limpiar(ruta):
    """Elimina un archivo temporal. Nunca lanza."""
    try:
        if ruta and os.path.exists(ruta):
            os.remove(ruta)
    except Exception:
        pass
