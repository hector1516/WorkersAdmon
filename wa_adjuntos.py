"""
wa_adjuntos.py — fotos y documentos que llegan por WhatsApp
===========================================================

Cuando un usuario registrado manda una imagen (o un documento de imagen) al
bot, el webhook la descarga de OpenWA, la deja en disco y guarda la referencia
en `HUB_BotAdjuntos` (migración 0077). La acción que la usa —hoy, el ticket de
OxxoGas de `wa_acciones`— solo maneja el id y la ruta, nunca los bytes.

Contrato:

    recibir(datos, persona, conn=None) -> dict | None
    marcar_usado(id_adjunto, conn=None) -> bool

`recibir` devuelve:

    {"id": 12, "ruta": "/tmp/wa_adjuntos/ab12....jpg", "mime": "image/jpeg",
     "nombre": "ticket.jpg", "bytes": 184320}

o `{"error": "grande"}` si pasa de `MAX_BYTES`, y `None` si no hay adjunto,
si la descarga falló o si el tipo no es imagen/documento.

Nunca lanza: el webhook necesita responder 200 aunque OpenWA no mande el
archivo. Un fallo se queda en el log y el mensaje ya quedó guardado.
"""
import os
import tempfile
import uuid

from tz_mx import now_mx

# Tope del archivo que se acepta. Una foto de iPhone no pasa de 6 MB; 10 MB
# deja aire para una captura de pantalla sin llenar el disco del contenedor.
MAX_BYTES = 10 * 1024 * 1024

# Lo que el bot sabe usar como foto de ticket.
MIME_IMAGEN = ("image/jpeg", "image/jpg", "image/png", "image/webp",
               "image/heic", "image/heif")

TIPOS = ("image", "document")

_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/heic": ".heic",
    "image/heif": ".heif",
    "application/pdf": ".pdf",
}

MAX_NOMBRE = 200
MAX_MIME = 100
MAX_CHAT = 80
MAX_MENSAJE = 120
MAX_RUTA = 400


def _log(mensaje):
    print(f"[wa_adjuntos] {mensaje}", flush=True)


def carpeta():
    """Donde viven los adjuntos. `WA_ADJUNTOS_DIR` manda (en docker: /data)."""
    base = (os.environ.get("WA_ADJUNTOS_DIR") or "").strip()
    if not base:
        base = os.path.join(tempfile.gettempdir(), "wa_adjuntos")
    try:
        os.makedirs(base, exist_ok=True)
    except Exception as exc:
        _log(f"no se pudo crear {base}: {exc}")
    return base


def _conexion(conn):
    """Conexión a usar. La compartida de `eccsa_db` NO se cierra aquí."""
    if conn is not None:
        return conn
    import eccsa_db
    return eccsa_db.get_connection()


def _texto(valor, limite):
    txt = str(valor or "").strip()
    return txt[:limite] or None


def _extension(mime, nombre):
    """Sufijo para el archivo temporal: por MIME y, si no, por el nombre."""
    mime = str(mime or "").lower()
    if mime in _EXT:
        return _EXT[mime]
    _, ext = os.path.splitext(str(nombre or ""))
    return ext[:10].lower() if ext else ".bin"


def _guardar_archivo(datos, mime, nombre):
    """Escribe el archivo con un id opaco. Devuelve la ruta completa."""
    ruta = os.path.join(carpeta(), f"{uuid.uuid4().hex}{_extension(mime, nombre)}")
    with open(ruta, "wb") as salida:
        salida.write(datos)
    return ruta


def _insertar(chat_id, id_usuario, id_mensaje, tipo, nombre, mime, ruta, conn):
    """Guarda la referencia. Devuelve el Id o None si la tabla no está."""
    conexion = _conexion(conn)
    with conexion.cursor() as cur:
        cur.execute(
            "INSERT INTO HUB_BotAdjuntos "
            "(ChatId, IdUsuario, IdMensaje, Tipo, Nombre, MimeType, Ruta, "
            " Fecha, Usado) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 0); "
            "SELECT CAST(SCOPE_IDENTITY() AS INT) AS new_id;",
            (chat_id, id_usuario, id_mensaje, tipo, nombre, mime, ruta,
             now_mx()))
        fila = cur.fetchone()
    conexion.commit()
    if not fila:
        return None
    try:
        return int(fila[0])
    except (TypeError, ValueError, IndexError):
        return None


def recibir(datos, persona, conn=None):
    """
    Descarga y guarda el adjunto del mensaje, si lo es.

    `datos` es lo que arma `panel/wa_webhook._extraer` (chat_id, id_mensaje,
    tipo) y `persona` el usuario registrado (`HUB_Users.Id`). Solo se descarga
    para usuarios registrados: el webhook ni siquiera llama a esta función
    cuando el teléfono no está en `HUB_UsuariosWhatsapp`.
    """
    try:
        tipo = str(datos.get("tipo") or "").strip().lower()
        if tipo not in TIPOS:
            return None
        chat_id = datos.get("chat_id")
        id_mensaje = datos.get("id_mensaje")
        if not chat_id or not id_mensaje:
            _log("mensaje sin chat o sin id: no se puede pedir el archivo")
            return None
        id_usuario = None
        if isinstance(persona, dict) and persona.get("id") is not None:
            try:
                id_usuario = int(persona["id"])
            except (TypeError, ValueError):
                id_usuario = None

        import openwa_client
        ok, contenido, mime, nombre, detalle = openwa_client.descargar_media(
            chat_id, id_mensaje, maximo=MAX_BYTES)
        if not ok:
            _log(f"no se descargo el adjunto de {chat_id}: {detalle}")
            if "MB" in str(detalle):
                return {"error": "grande"}
            return None

        if len(contenido) > MAX_BYTES:
            _log(f"adjunto de {chat_id} demasiado grande ({len(contenido)} B)")
            return {"error": "grande"}

        mime = (mime or "").lower()
        nombre = nombre or f"adjunto{_extension(mime, '')}"
        try:
            ruta = _guardar_archivo(contenido, mime, nombre)
        except Exception as exc:
            _log(f"no se pudo escribir el adjunto: {exc}")
            return None

        adjunto = {
            "id": None,
            "ruta": ruta[:MAX_RUTA],
            "mime": mime[:MAX_MIME],
            "nombre": _texto(nombre, MAX_NOMBRE),
            "bytes": len(contenido),
        }
        try:
            adjunto["id"] = _insertar(
                _texto(chat_id, MAX_CHAT), id_usuario,
                _texto(id_mensaje, MAX_MENSAJE), tipo,
                adjunto["nombre"], adjunto["mime"], adjunto["ruta"], conn)
        except Exception as exc:
            # El archivo ya está en disco y sirve para la acción de ahora; no
            # se pierde el ticket porque falte la migración 0077.
            _log(f"no se pudo guardar la referencia del adjunto: {exc}")
        return adjunto
    except Exception as exc:
        _log(f"adjunto ignorado: {exc}")
        return None


def ultimo_pdf(chat_id, conn=None):
    """Busca el PDF más reciente no usado del chat en HUB_BotAdjuntos.
    Devuelve dict con id, ruta, nombre o None. Nunca lanza."""
    try:
        conexion = _conexion(conn)
        with conexion.cursor() as cur:
            cur.execute(
                "SELECT TOP 1 Id, Ruta, Nombre, MimeType "
                "FROM HUB_BotAdjuntos "
                "WHERE ChatId = %s AND MimeType = 'application/pdf' "
                "AND Usado = 0 "
                "ORDER BY Id DESC",
                (_texto(chat_id, MAX_CHAT),))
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
        _log(f"no se pudo buscar ultimo PDF: {exc}")
        return None
