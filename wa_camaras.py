"""
wa_camaras.py — Captura de imagen y GIF de las cámaras Hikvision
=================================================================
Cámaras (IP 10.188.141.100, credenciales admin / 203ccs417):
  - Canal 101: Exterior
  - Canal 102: Oficina
  - Canal 103: Ingeniería (RTSP no funciona, solo snapshot)

Endpoints Hikvision ISAPI:
  Snapshot: http://cam/ISAPI/Streaming/channels/{ch}/picture
  RTSP:     rtsp://admin:pass@cam:554/Streaming/Channels/{ch}

Credenciales se leen de HUB_Config (claves: cam_ip, cam_user, cam_pass)
o del entorno (CAM_IP, CAM_USER, CAM_PASS).
"""

import base64
import os
import subprocess
import tempfile
from urllib.parse import quote

import requests

# Mapeo de área -> canal Hikvision
AREA_CANAL = {
    "exterior": 101,
    "oficina": 102,
    "ingenieria": 103,
    "ingeniería": 103,
}

# Configuración por defecto (se sobreescribe con HUB_Config o entorno)
CAM_IP_DEF = "10.188.141.100"
CAM_USER_DEF = "admin"
CAM_PASS_DEF = "203ccs417"

# Canales con RTSP funcional (para GIF/video)
RTSP_OK = {101, 102}  # 103 falla


def _leer_config():
    """Lee configuración de cámaras desde HUB_Config o entorno."""
    ip = os.environ.get("CAM_IP")
    user = os.environ.get("CAM_USER")
    pwd = os.environ.get("CAM_PASS")

    if ip and user and pwd:
        return ip, user, pwd

    try:
        import eccsa_db as db
        vals = db.get_config_values(["cam_ip", "cam_user", "cam_pass"])
        ip = ip or vals.get("cam_ip", "").strip()
        user = user or vals.get("cam_user", "").strip()
        pwd = pwd or vals.get("cam_pass", "").strip()
    except Exception:
        pass

    return (
        ip or CAM_IP_DEF,
        user or CAM_USER_DEF,
        pwd or CAM_PASS_DEF,
    )


def _url_snapshot(canal):
    """URL del snapshot ISAPI para un canal."""
    ip, user, pwd = _leer_config()
    return f"http://{ip}/ISAPI/Streaming/channels/{canal}/picture"


def _url_rtsp(canal):
    """URL RTSP para un canal."""
    ip, user, pwd = _leer_config()
    return f"rtsp://{user}:{pwd}@{ip}:554/Streaming/Channels/{canal}"


def _canal_desde_area(area):
    """Convierte 'exterior'/'oficina'/'ingenieria' a canal Hikvision."""
    key = (area or "").strip().lower()
    # Normalizar acentos
    key = key.replace("í", "i").replace("é", "e").replace("á", "a").replace("ó", "o").replace("ú", "u")
    return AREA_CANAL.get(key)


def obtener_snapshot(area, timeout=10):
    """
    Descarga el snapshot live de una cámara.
    Devuelve (ok, bytes_jpeg, error_msg).
    """
    canal = _canal_desde_area(area)
    if not canal:
        return False, None, f"Área desconocida: {area}. Usa: exterior, oficina, ingeniería"

    url = _url_snapshot(canal)
    cam_ip, cam_user, cam_pass = _leer_config()

    try:
        r = requests.get(
            url,
            auth=(cam_user, cam_pass),
            timeout=timeout,
            stream=True,
        )
        if r.status_code != 200:
            return False, None, f"HTTP {r.status_code} al pedir snapshot canal {canal}"

        # Leer por bloques, tope 10 MB
        datos = b""
        for chunk in r.iter_content(chunk_size=64 * 1024):
            if not chunk:
                continue
            datos += chunk
            if len(datos) > 10 * 1024 * 1024:
                return False, None, "Snapshot supera 10 MB"

        if not datos:
            return False, None, "Snapshot vacío"

        # Verificar que es JPEG
        if not datos.startswith(b"\xff\xd8\xff"):
            return False, None, "La respuesta no es un JPEG válido"

        return True, datos, None

    except requests.exceptions.Timeout:
        return False, None, f"Timeout ({timeout}s) al conectar con la cámara"
    except requests.exceptions.ConnectionError:
        return False, None, "No se pudo conectar a la cámara (red/credenciales)"
    except Exception as e:
        return False, None, f"Error inesperado: {type(e).__name__}: {e}"


def crear_gif(area, duracion=10, fps=5, ancho=480, timeout=30):
    """
    Crea un GIF animado desde el stream RTSP de una cámara.
    Devuelve (ok, bytes_gif, error_msg).

    - duracion: segundos a grabar (max recomendado 15 para WhatsApp)
    - fps: cuadros por segundo (5 = archivo pequeño)
    - ancho: ancho en px, alto se calcula proporcional
    """
    canal = _canal_desde_area(area)
    if not canal:
        return False, None, f"Área desconocida: {area}. Usa: exterior, oficina, ingeniería"

    if canal not in RTSP_OK:
        return False, None, f"La cámara de {area} (canal {canal}) no tiene RTSP funcional"

    rtsp_url = _url_rtsp(canal)

    # Archivos temporales
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tmp_mp4:
        mp4_path = tmp_mp4.name
    with tempfile.NamedTemporaryFile(suffix=".gif", delete=False) as tmp_gif:
        gif_path = tmp_gif.name

    try:
        # 1. Grabar MP4 desde RTSP (duración limitada) - sin audio (-an)
        cmd_grabar = [
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-rtsp_transport", "tcp",
            "-an",
            "-i", rtsp_url,
            "-t", str(duracion),
            "-c", "copy",
            "-y", mp4_path,
        ]
        res = subprocess.run(cmd_grabar, capture_output=True, timeout=timeout + 5)
        if res.returncode != 0 or not os.path.exists(mp4_path) or os.path.getsize(mp4_path) == 0:
            err = res.stderr.decode("utf-8", errors="ignore")[:200]
            return False, None, f"ffmpeg grabó falló (code {res.returncode}): {err}"

        # 2. Convertir MP4 a GIF (fps + resize)
        cmd_gif = [
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-i", mp4_path,
            "-vf", f"fps={fps},scale={ancho}:-1:flags=lanczos",
            "-y", gif_path,
        ]
        res = subprocess.run(cmd_gif, capture_output=True, timeout=timeout)
        if res.returncode != 0 or not os.path.exists(gif_path) or os.path.getsize(gif_path) == 0:
            err = res.stderr.decode("utf-8", errors="ignore")[:200]
            return False, None, f"ffmpeg GIF falló (code {res.returncode}): {err}"

        # Leer GIF resultante
        with open(gif_path, "rb") as f:
            gif_bytes = f.read()

        # Verificar tamaño (WhatsApp ~16 MB, nos damos margen)
        if len(gif_bytes) > 14 * 1024 * 1024:
            return False, None, f"GIF muy grande ({len(gif_bytes)//1024} KB). Reduce duración/fps/ancho."

        return True, gif_bytes, None

    except subprocess.TimeoutExpired:
        return False, None, f"Timeout ({timeout}s) creando GIF"
    except Exception as e:
        return False, None, f"Error creando GIF: {type(e).__name__}: {e}"
    finally:
        # Limpiar temporales
        for p in (mp4_path, gif_path):
            try:
                if os.path.exists(p):
                    os.unlink(p)
            except Exception:
                pass


def snapshot_base64(area):
    """Snapshot listo para enviar por WhatsApp (base64 + mimetype)."""
    ok, datos, err = obtener_snapshot(area)
    if not ok:
        return None, err
    b64 = base64.b64encode(datos).decode("ascii")
    return f"data:image/jpeg;base64,{b64}", None


def gif_base64(area, duracion=10, fps=5, ancho=480):
    """GIF listo para enviar por WhatsApp (base64 + mimetype)."""
    ok, datos, err = crear_gif(area, duracion, fps, ancho)
    if not ok:
        return None, err
    b64 = base64.b64encode(datos).decode("ascii")
    return f"data:image/gif;base64,{b64}", None


# ─── Comandos de texto para el bot ───
CAMARAS_AYUDA = (
    "Cámaras live:\n"
    "  cam exterior      → foto live cámara exterior\n"
    "  cam oficina       → foto live cámara oficina\n"
    "  cam ingeniería    → foto live cámara ingeniería\n\n"
    "GIFs (10 seg, RTSP):\n"
    "  gif exterior      → GIF 10s cámara exterior\n"
    "  gif oficina       → GIF 10s cámara oficina\n"
    "  (ingeniería no tiene RTSP)\n\n"
    "También: cam exterior 5  → foto (5s timeout, opcional)"
)


def procesar_comando_camara(texto):
    """
    Parsea comandos de cámara/GIF.
    Devuelve (accion, area, params_dict) o None si no es comando de cámara.
    """
    if not texto:
        return None
    norm = texto.strip().lower()
    norm = norm.replace("í", "i").replace("é", "e").replace("á", "a").replace("ó", "o").replace("ú", "u")

    partes = norm.split()
    if not partes:
        return None

    cmd = partes[0]
    if cmd not in ("cam", "gif", "cámara", "camara"):
        return None

    if len(partes) < 2:
        return {"accion": "ayuda"}

    area = partes[1]

    # Parámetros opcionales
    params = {}
    if cmd == "gif":
        if len(partes) >= 3:
            try:
                params["duracion"] = max(1, min(15, int(partes[2])))
            except ValueError:
                pass
        if len(partes) >= 4:
            try:
                params["fps"] = max(1, min(10, int(partes[3])))
            except ValueError:
                pass
        if len(partes) >= 5:
            try:
                params["ancho"] = max(160, min(720, int(partes[4])))
            except ValueError:
                pass
    else:  # cam / snapshot
        if len(partes) >= 3:
            try:
                params["timeout"] = max(2, min(30, int(partes[2])))
            except ValueError:
                pass

    return {"accion": cmd, "area": area, "params": params}


def ejecutar_comando_camara(comando):
    """
    Ejecuta un comando de cámara parseado por procesar_comando_camara.
    Devuelve (ok, bytes, mimetype) en éxito, o (False, mensaje_error, None) en error.
    """
    if not comando or "accion" not in comando:
        return False, "Comando no reconocido. " + CAMARAS_AYUDA, None

    if comando["accion"] == "ayuda":
        return False, CAMARAS_AYUDA, "text/plain"

    accion = comando["accion"]
    area = comando["area"]
    params = comando.get("params", {})

    if accion in ("cam", "cámara", "camara"):
        timeout = params.get("timeout", 10)
        ok, datos, err = obtener_snapshot(area, timeout)
        if not ok:
            return False, f"Snapshot {area}: {err}", None
        return True, datos, "image/jpeg"

    elif accion == "gif":
        duracion = params.get("duracion", 10)
        fps = params.get("fps", 5)
        ancho = params.get("ancho", 480)
        ok, datos, err = crear_gif(area, duracion, fps, ancho)
        if not ok:
            return False, f"GIF {area}: {err}", None
        return True, datos, "image/gif"

    return False, "Acción no soportada", None