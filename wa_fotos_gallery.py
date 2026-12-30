"""wa_fotos_gallery.py - Worker que permite subir fotos a photo-gallery desde WhatsApp.

Flujo (solo por menú):
  1. Usuario envía "menu fotos" / "subir" -> bot pide foto
  2. Usuario envía foto -> bot pregunta qué es (reporte/vale/evidencia)
  3. Usuario elige tipo y da referencia/fecha -> bot sube y confirma

El menú general sigue en wa_bot. Este worker solo atiende los comandos
explícitos de galería; así «menú» no produce dos respuestas.

Corre como worker cada 15 segundos.
"""
import os
import sys
import time
import json
import re
import datetime
import unicodedata
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from worker_heartbeat import heartbeat
import eccsa_db as db
import openwa_client as wa

import logging
log = logging.getLogger("wa_fotos_gallery")

LOOP_INTERVAL = int(os.environ.get("WA_GALLERY_SEG", "15"))
MAX_POR_CICLO = int(os.environ.get("WA_GALLERY_MAX", "10"))
ESTADO_EXPIRA_MIN = 10

GALLERY_URL = os.environ.get("GALLERY_URL", "https://photos.ecc-sa.com.mx")

MENU_TEXTO = (
    "📷 Galería ECCSA - ¿Qué quieres hacer?\n\n"
    "1. 📸 Subir fotos -> escribe *subir*\n"
    "2. 📁 Ver álbumes -> escribe *albumes*\n"
    "3. ❓ Ayuda -> escribe *ayuda fotos*\n\n"
    "Ver galería: " + GALLERY_URL
)

AYUDA_TEXTO = (
    "❓ Ayuda - Galería ECCSA\n\n"
    "📸 Subir fotos: envía *subir* y luego envía la foto\n"
    "📁 Ver álbumes: envía *albumes*\n"
    "🔗 Ver galería: " + GALLERY_URL + "\n\n"
    "Las fotos no llevan tu nombre. Cualquiera del equipo las ve.\n"
    "Los álbumes son días del calendario."
)

# Intents que pertenecen a la galería. El menú general («menú», números,
# «ayuda») queda fuera a propósito: lo contesta wa_bot.
INTENTOS_GALERIA = (
    "menu fotos",
    "fotos",
    "galeria",
    "subir",
    "subir fotos",
    "subir foto",
    "albumes",
    "ayuda fotos",
    "help fotos",
)

TIPO_MENU = (
    "¿Qué es esta foto?\n\n"
    "1. Reporte de servicio\n"
    "2. Vale / ticket\n"
    "3. Evidencia / otro\n"
    "4. Cancelar\n\n"
    "Responde con el número."
)


def _normalizar(texto):
    """Minúsculas, sin acentos y espacios colapsados (para comparar)."""
    txt = unicodedata.normalize("NFD", str(texto or ""))
    txt = "".join(c for c in txt if unicodedata.category(c) != "Mn")
    return " ".join(txt.lower().split())


def es_intento_galeria(texto):
    """¿Este mensaje es un comando de la galería y no del bot general?"""
    return _normalizar(texto) in INTENTOS_GALERIA


def _normalizar_telefono(tel):
    if not tel:
        return None
    digits = re.sub(r'\D', '', str(tel))
    if len(digits) >= 10:
        return digits[-10:]
    return digits


def _get_user_by_phone(telefono):
    tel_norm = _normalizar_telefono(telefono)
    if not tel_norm:
        return None
    try:
        conn = db.get_connection()
        with conn.cursor(as_dict=True) as cur:
            cur.execute(
                "SELECT u.Id, u.Email, u.Nombre, uw.Telefono FROM HUB_Users u "
                "INNER JOIN HUB_UsuariosWhatsapp uw ON uw.IdUsuario = u.Id "
                "WHERE uw.Activo = 1 AND u.Activo = 1"
            )
            for row in cur.fetchall():
                if _normalizar_telefono(row["Telefono"]) == tel_norm:
                    return row["Id"], row["Email"], row["Nombre"]
    except Exception as e:
        log.warning("Error buscando usuario por teléfono %s: %s", telefono, e)
    return None


def _enviar_texto(telefono, texto):
    try:
        ok, _detalle = wa.enviar_texto(telefono + "@c.us", texto)
        return ok
    except Exception as e:
        log.warning("Error enviando texto a %s: %s", telefono, e)
        return False


def _get_albums():
    try:
        req = urllib.request.Request(GALLERY_URL + "/api/albums")
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
            return data.get("albums", [])
    except Exception as e:
        log.warning("Error obteniendo álbumes: %s", e)
        return []


def _generar_token(email):
    return f"{email}|{int(time.time())}"


def _subir_foto(media_bytes, mimetype, token, fecha, tipo=None, referencia=None, nota=None):
    try:
        boundary = "----WebKitFormBoundary7MA4YWxkTrZu0gW"

        def field(name, value):
            return [
                ("--" + boundary + "\r\n").encode("ascii"),
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("ascii"),
                str(value).encode("utf-8"),
                b"\r\n",
            ]

        parts = []
        parts.append(("--" + boundary + "\r\n").encode("ascii"))
        parts.append(b'Content-Disposition: form-data; name="file"; filename="photo.jpg"\r\n')
        parts.append(("Content-Type: " + mimetype + "\r\n\r\n").encode("ascii"))
        parts.append(media_bytes)
        parts.append(b"\r\n")
        for name, value in (("token", token), ("fecha", fecha), ("tipo", tipo), ("referencia", referencia), ("nota", nota)):
            if value:
                parts.extend(field(name, value))
        parts.append(("--" + boundary + "--\r\n").encode("ascii"))
        data = b"".join(parts)

        req = urllib.request.Request(GALLERY_URL + "/api/upload", data=data, headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Authorization": f"Bearer {token}"
        })
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())
    except Exception as e:
        log.warning("Error subiendo foto: %s", e)
        return None


def _formato_fecha(fecha_str):
    try:
        d = datetime.datetime.strptime(fecha_str, "%Y-%m-%d")
        meses = ["enero", "febrero", "marzo", "abril", "mayo", "junio",
                 "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
        return f"{d.day} de {meses[d.month-1]} {d.year}"
    except Exception:
        return fecha_str


def _menu_albumes():
    albums = _get_albums()
    if not albums:
        return "No hay álbumes todavía. Responde con una fecha (AAAA-MM-DD) o 'hoy'."
    lines = ["Álbumes recientes:"]
    for i, a in enumerate(albums[:5], 1):
        fecha_txt = _formato_fecha(a["fecha"])
        lines.append(f"{i}. {fecha_txt} ({a['total']} foto{'s' if a['total'] != 1 else ''})")
    lines.append("\nResponde con el número del álbum, una fecha AAAA-MM-DD, o 'hoy'.")
    return "\n".join(lines)


def _sql_buscar_estado(cur, telefono, estados):
    placeholders = ", ".join(["%s"] * len(estados))
    cur.execute(
        f"SELECT TOP 1 * FROM HUB_WhatsAppGalleryState WHERE Estado IN ({placeholders}) AND FechaExpiracion > GETDATE() ORDER BY Id DESC",
        tuple(estados),
    )
    tel_norm = _normalizar_telefono(telefono)
    for row in cur.fetchall():
        if _normalizar_telefono(row.get("Telefono")) == tel_norm:
            return row
    # fallback if TOP 1 didn't match phone (multiple users)
    cur.execute(
        f"SELECT * FROM HUB_WhatsAppGalleryState WHERE Estado IN ({placeholders}) AND FechaExpiracion > GETDATE() ORDER BY Id DESC",
        tuple(estados),
    )
    for row in cur.fetchall():
        if _normalizar_telefono(row.get("Telefono")) == tel_norm:
            return row
    return None


def _get_estado(telefono, estados):
    try:
        conn = db.get_connection()
        with conn.cursor(as_dict=True) as cur:
            return _sql_buscar_estado(cur, telefono, estados)
    except Exception as e:
        log.warning("Error buscando estado: %s", e)
        return None


def _cancelar_previos(telefono):
    try:
        conn = db.get_connection()
        with conn.cursor(as_dict=True) as cur:
            cur.execute("SELECT Id, Telefono FROM HUB_WhatsAppGalleryState WHERE Estado NOT IN ('procesado','expirado','cancelado')")
            for row in cur.fetchall():
                if _normalizar_telefono(row.get("Telefono")) == _normalizar_telefono(telefono):
                    cur.execute("UPDATE HUB_WhatsAppGalleryState SET Estado = 'cancelado' WHERE Id = %s", (row["Id"],))
            conn.commit()
    except Exception as e:
        log.warning("Error cancelando estados previos: %s", e)


def _crear_estado_esperando_foto(id_usuario, telefono):
    try:
        _cancelar_previos(telefono)
        conn = db.get_connection()
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO HUB_WhatsAppGalleryState (IdUsuario, Telefono, MediaId, ChatId, Estado, FechaExpiracion) "
                "VALUES (%s, %s, %s, %s, 'esperando_foto', DATEADD(minute, %s, GETDATE()))",
                (id_usuario, telefono, '', '', ESTADO_EXPIRA_MIN)
            )
            conn.commit()
        return True
    except Exception as e:
        log.warning("Error creando estado esperando_foto: %s", e)
        return False


def _actualizar_estado(estado_id, **campos):
    if not campos:
        return False
    permitidos = {"Estado", "MediaId", "ChatId", "Tipo", "Referencia", "FechaSeleccionada", "FechaExpiracion"}
    sets = []
    vals = []
    for k, v in campos.items():
        if k in permitidos:
            sets.append(f"{k} = %s")
            vals.append(v)
    if not sets:
        return False
    vals.append(estado_id)
    sql = f"UPDATE HUB_WhatsAppGalleryState SET {', '.join(sets)} WHERE Id = %s"
    try:
        conn = db.get_connection()
        with conn.cursor() as cur:
            cur.execute(sql, tuple(vals))
            conn.commit()
        return True
    except Exception as e:
        # Fallback si migraci?n 0046 no aplicada (sin columnas Tipo/Referencia)
        if "Tipo" in campos or "Referencia" in campos:
            try:
                campos2 = {k: v for k, v in campos.items() if k not in ("Tipo", "Referencia")}
                if not campos2:
                    return False
                sets2, vals2 = [], []
                for k, v in campos2.items():
                    sets2.append(f"{k} = %s"); vals2.append(v)
                vals2.append(estado_id)
                conn = db.get_connection()
                with conn.cursor() as cur:
                    cur.execute(f"UPDATE HUB_WhatsAppGalleryState SET {', '.join(sets2)} WHERE Id = %s", tuple(vals2))
                    conn.commit()
                log.warning("Estado %s actualizado sin Tipo/Referencia (falta migraci?n 0046)", estado_id)
                return True
            except Exception as e2:
                log.warning("Error actualizando estado %s (fallback): %s", estado_id, e2)
        log.warning("Error actualizando estado %s: %s", estado_id, e)
        return False


def _limpiar_expirados():
    """Marca expirados y notifica una sola vez."""
    try:
        conn = db.get_connection()
        try:
            with conn.cursor(as_dict=True) as cur:
                cur.execute(
                    "SELECT Id, Telefono FROM HUB_WhatsAppGalleryState "
                    "WHERE Estado NOT IN ('procesado','expirado','cancelado') AND FechaExpiracion <= GETDATE()"
                )
                expirados = cur.fetchall()
            if not expirados:
                return
            with conn.cursor() as cur:
                for e in expirados:
                    cur.execute(
                        "UPDATE HUB_WhatsAppGalleryState SET Estado = 'expirado' WHERE Id = %s AND Estado NOT IN ('procesado','expirado','cancelado')",
                        (e["Id"],),
                    )
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise

        for e in expirados:
            _enviar_texto(e.get("Telefono"), "⏰ Tu solicitud de subir foto expiró. Envía *menu fotos* y elige *subir* para subir otra.")
    except Exception as e:
        log.warning("Error limpiando expirados: %s", e)


def _obtener_mensajes_entrantes(conn):
    cur = conn.cursor(as_dict=True)
    cur.execute("""
        SELECT TOP %s Id, IdMensaje, ChatId, Telefono, Texto, Crudo, Direccion, Estado
        FROM HUB_WhatsappEntrante
        WHERE Direccion = 'IN' AND Estado = 'NUEVO'
        ORDER BY Fecha ASC
    """, (MAX_POR_CICLO,))
    return cur.fetchall()


def _marcar_procesado(msg_id):
    try:
        conn = db.get_connection()
        with conn.cursor() as cur:
            cur.execute("UPDATE HUB_WhatsappEntrante SET Estado = 'PROCESADO' WHERE Id = %s", (msg_id,))
            conn.commit()
    except Exception as e:
        log.warning("No se pudo marcar mensaje %s: %s", msg_id, e)


def _es_imagen(crudo_json):
    try:
        data = json.loads(crudo_json)
        msg_data = data.get("data", {})
        return msg_data.get("type") == "image" or msg_data.get("hasMedia", False)
    except Exception:
        return False


def _get_media_id(crudo_json):
    try:
        data = json.loads(crudo_json)
        msg_data = data.get("data", {})
        return msg_data.get("id")
    except Exception:
        return None


def _resolver_fecha(texto):
    t = (texto or "").strip().lower()
    if t in ("hoy", "today"):
        return datetime.datetime.now().strftime("%Y-%m-%d"), None
    if re.match(r"^\d{4}-\d{2}-\d{2}$", t):
        try:
            datetime.datetime.strptime(t, "%Y-%m-%d")
            return t, None
        except ValueError:
            return None, "Fecha inválida. Usa AAAA-MM-DD o 'hoy'."
    if t.isdigit():
        idx = int(t) - 1
        albums = _get_albums()
        if 0 <= idx < len(albums[:5]):
            return albums[idx]["fecha"], None
    return None, "Responde con número de álbum, fecha AAAA-MM-DD o 'hoy'."


def _subir_estado(estado, telefono):
    user_info = _get_user_by_phone(telefono)
    if not user_info:
        _enviar_texto(telefono, "No estás vinculado al sistema. Contacta a soporte.")
        return False
    _id_usuario, email, _nombre = user_info
    media_id = estado.get("MediaId")
    chat_id = estado.get("ChatId")
    fecha = estado.get("FechaSeleccionada")
    tipo = estado.get("Tipo")
    referencia = estado.get("Referencia")
    if not (media_id and chat_id and fecha):
        _enviar_texto(telefono, "Faltan datos de la foto. Envía *menu fotos* y empieza de nuevo.")
        _actualizar_estado(estado["Id"], Estado="cancelado")
        return False

    ok, media_bytes, mimetype, _nombre_archivo, detalle = wa.descargar_media(chat_id, media_id)
    if not ok:
        _enviar_texto(telefono, f"No se pudo descargar la foto: {detalle}")
        return False

    token = _generar_token(email)
    result = _subir_foto(media_bytes, mimetype, token, fecha, tipo=tipo, referencia=referencia)
    if result and result.get("id"):
        fecha_txt = _formato_fecha(fecha)
        extra = ""
        if tipo:
            extra = f"\nTipo: {tipo}" + (f"\nReferencia: {referencia}" if referencia else "")
        _enviar_texto(telefono, f"✅ Foto guardada en el álbum del {fecha_txt}.{extra}\nVer galería: {GALLERY_URL}")
        _actualizar_estado(estado["Id"], Estado="procesado")
        return True

    _enviar_texto(telefono, "Error al subir la foto. Intenta de nuevo.")
    return False


def _procesar_comando_menu(telefono, texto, id_usuario):
    t = _normalizar(texto)
    if t in ("menu fotos", "fotos", "galeria"):
        _enviar_texto(telefono, MENU_TEXTO)
        return True
    if t in ("subir", "subir fotos", "subir foto"):
        if _crear_estado_esperando_foto(id_usuario, telefono):
            _enviar_texto(telefono, "📸 Envía la foto que quieres subir.\n(Proceso solo por menú; si te equivocas responde *cancelar*.)")
        else:
            _enviar_texto(telefono, "No pude iniciar la subida. Intenta de nuevo.")
        return True
    if t == "albumes":
        _enviar_texto(telefono, _menu_albumes())
        return True
    if t in ("ayuda fotos", "help fotos"):
        _enviar_texto(telefono, AYUDA_TEXTO)
        return True
    return False


def _procesar_mensaje_entrante(msg):
    telefono = msg["Telefono"]
    chat_id = msg["ChatId"]
    texto = (msg.get("Texto") or "").strip()
    msg_id = msg["Id"]
    crudo = msg.get("Crudo")

    user_info = _get_user_by_phone(telefono)
    if not user_info:
        _enviar_texto(telefono, "No estás vinculado al sistema. Contacta a soporte para vincular tu número de WhatsApp.")
        _marcar_procesado(msg_id)
        return

    id_usuario, _email, _nombre = user_info
    texto_lower = texto.lower()

    # Cancelación global
    estado_activo = _get_estado(telefono, ["esperando_foto", "esperando_tipo", "esperando_fecha", "esperando_reporte", "esperando_vale"])
    if estado_activo and texto_lower in ("cancelar", "cancela"):
        _actualizar_estado(estado_activo["Id"], Estado="cancelado")
        _enviar_texto(telefono, "Cancelado. Envía *menu fotos* cuando quieras.")
        _marcar_procesado(msg_id)
        return

    # Comandos menú
    if _procesar_comando_menu(telefono, texto, id_usuario):
        _marcar_procesado(msg_id)
        return

    # Foto recibida: solo si hay estado esperando_foto
    if _es_imagen(crudo):
        estado = _get_estado(telefono, ["esperando_foto"])
        if not estado:
            _enviar_texto(telefono, "Para subir fotos usa el menú: envía *menu fotos* y elige *subir*.")
            _marcar_procesado(msg_id)
            return
        media_id = _get_media_id(crudo)
        if not media_id:
            _enviar_texto(telefono, "No pude leer la imagen. Intenta de nuevo.")
            _marcar_procesado(msg_id)
            return
        _actualizar_estado(estado["Id"], MediaId=media_id, ChatId=chat_id, Estado="esperando_tipo", FechaExpiracion=None)
        # refrescar expiración
        try:
            conn = db.get_connection()
            with conn.cursor() as cur:
                cur.execute("UPDATE HUB_WhatsAppGalleryState SET FechaExpiracion = DATEADD(minute, %s, GETDATE()) WHERE Id=%s", (ESTADO_EXPIRA_MIN, estado["Id"]))
                conn.commit()
        except Exception:
            pass
        _enviar_texto(telefono, TIPO_MENU)
        _marcar_procesado(msg_id)
        return

    # Estados de conversación
    estado_tipo = _get_estado(telefono, ["esperando_tipo"])
    if estado_tipo:
        if texto_lower == "1":
            _actualizar_estado(estado_tipo["Id"], Tipo="REPORTE", Estado="esperando_reporte")
            _enviar_texto(telefono, "Escribe el número de reporte (solo número).")
        elif texto_lower == "2":
            _actualizar_estado(estado_tipo["Id"], Tipo="VALE", Estado="esperando_vale")
            _enviar_texto(telefono, "Escribe el folio/número de vale o ticket.")
        elif texto_lower == "3":
            _actualizar_estado(estado_tipo["Id"], Tipo="EVIDENCIA", Estado="esperando_fecha")
            _enviar_texto(telefono, "¿A qué fecha/álbum lo guardo?\n\n" + _menu_albumes())
        elif texto_lower == "4":
            _actualizar_estado(estado_tipo["Id"], Estado="cancelado")
            _enviar_texto(telefono, "Cancelado. Envía *menu fotos* cuando quieras.")
        else:
            _enviar_texto(telefono, TIPO_MENU)
        _marcar_procesado(msg_id)
        return

    estado_ref = _get_estado(telefono, ["esperando_reporte", "esperando_vale"])
    if estado_ref:
        ref = texto.strip()
        if not ref:
            _enviar_texto(telefono, "Escribe una referencia válida.")
            _marcar_procesado(msg_id)
            return
        _actualizar_estado(estado_ref["Id"], Referencia=ref[:100], Estado="esperando_fecha")
        _enviar_texto(telefono, f"Referencia guardada: {ref[:100]}\n\n¿A qué fecha/álbum lo guardo?\nResponde número de álbum, AAAA-MM-DD o 'hoy'.")
        _marcar_procesado(msg_id)
        return

    estado_fecha = _get_estado(telefono, ["esperando_fecha"])
    if estado_fecha:
        fecha, err = _resolver_fecha(texto)
        if err:
            _enviar_texto(telefono, err)
            _marcar_procesado(msg_id)
            return
        _actualizar_estado(estado_fecha["Id"], FechaSeleccionada=fecha)
        estado_fecha["FechaSeleccionada"] = fecha
        # recargar estado completo
        estado_full = _get_estado(telefono, ["esperando_fecha"])
        if estado_full:
            estado_full["FechaSeleccionada"] = fecha
            _subir_estado(estado_full, telefono)
        else:
            _enviar_texto(telefono, "No encontré la solicitud activa. Envía *menu fotos* para iniciar.")
        _marcar_procesado(msg_id)
        return

    # Si mandan imagen mientras hay flujo activo (tipo/fecha/ref), recordar.
    if _es_imagen(crudo) and _get_estado(telefono, ["esperando_tipo", "esperando_reporte", "esperando_vale", "esperando_fecha"]):
        _enviar_texto(telefono, "Ya tienes una foto en proceso. Responde la pregunta actual o escribe *cancelar* para empezar de nuevo.")
        _marcar_procesado(msg_id)
        return

    # Si mandan texto mientras esperan foto, recordar.
    if (not _es_imagen(crudo)) and _get_estado(telefono, ["esperando_foto"]):
        _enviar_texto(telefono, "Estoy esperando la foto. Env?ala ahora, o escribe *cancelar*.")
        _marcar_procesado(msg_id)
        return

    # Nada que hacer
    _marcar_procesado(msg_id)


def main():
    log.info("Worker wa_fotos_gallery iniciado (ciclo %ds)", LOOP_INTERVAL)
    while True:
        try:
            conn = db.get_connection()
            mensajes = _obtener_mensajes_entrantes(conn)
            conn.close()

            for msg in mensajes:
                try:
                    _procesar_mensaje_entrante(msg)
                except Exception as e:
                    log.exception("Error procesando mensaje #%s: %s", msg.get("Id"), e)
                    try:
                        _marcar_procesado(msg.get("Id"))
                    except Exception:
                        pass

            _limpiar_expirados()
            heartbeat("wa_fotos_gallery", detail=f"procesados={len(mensajes)}", count=len(mensajes))
        except Exception as e:
            log.exception("Error en ciclo: %s", e)
            heartbeat("wa_fotos_gallery", detail=f"error: {e}")

        time.sleep(LOOP_INTERVAL)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [wa_fotos_gallery] %(message)s")
    main()
