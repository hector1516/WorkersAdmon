"""
panel/wa_webhook.py — receptor de mensajes entrantes de WhatsApp (OpenWA)
=========================================================================
OpenWA entrega un webhook por cada mensaje de la sesion de WhatsApp. La ruta
es publica (sin sesion ni CSRF) porque quien llama es el gateway, no una
persona: el secreto viaja en la propia ruta, `/api/wa/entrante/<token>`, ya
que OpenWA no siempre conserva cabeceras propias.

Esta fase guarda y, si la conversacion sigue en BOT, contesta:

  1. compara el token contra `HUB_Config.wa_bot_token` (tiempo constante);
  2. ignora lo que manda el propio bot (`fromMe`); de los grupos solo guarda
     el de ECCSita (`wa_grupo_eccsita_id`), sin contestar, y descarta el resto;
  3. deduplica por id de mensaje (OpenWA reintenta si no recibe 200);
  4. inserta en `HUB_WhatsappEntrante` y asegura la fila del chat en
     `HUB_WhatsappConversaciones` (nueva en estado BOT);
  5. si el chat esta en BOT, contesta: primero las acciones que escriben en
     Field (`wa_acciones`, fase 5) y, si no hay accion, el bot de reglas
     (`wa_bot.responder()`); la respuesta sale con `openwa_client.enviar_texto()`
     y se guarda como salida (Direccion OUT);
  6. responde 200 rapido con un JSON minimo.

Fase 5 (acciones): si el mensaje es una imagen o un documento de un usuario
registrado, `wa_adjuntos` lo descarga de OpenWA (tope 10 MB) y guarda la
referencia en `HUB_BotAdjuntos`. La accion de hoy es registrar el ticket de
OxxoGas con esa foto (`wa_acciones`). Si la descarga falla, el webhook responde
200 igual y avisa por el flujo normal: el mensaje ya esta guardado y la accion
puede pedir la foto otra vez.

El grupo de ECCSita se guarda en `HUB_GrupoMensajes` (ver `panel/eccsita.py`)
con su semana ISO en hora de Mexico. `wa_grupo_captura = 0` apaga la captura.
Si guardar el grupo falla, el webhook igual responde 200: OpenWA no debe
reintentar por culpa de la cronica.

Reglas:
  * NUNCA lanza hacia el servidor: un 500 hace que OpenWA reintente el mismo
    mensaje y, peor, puede cortar la entrega de los siguientes.
  * El cuerpo varia entre versiones de OpenWA: se guarda el JSON crudo y de ahi
    se extrae lo que se pueda, sin exigir una forma exacta.
  * Si el bot falla (sin configuracion, OpenWA caido, etc.) el webhook igual
    responde 200 y solo lo deja en el log: el mensaje ya quedo guardado y una
    persona puede contestarlo desde el panel.
"""
import hmac
import json
import time
from datetime import datetime, timezone

from tz_mx import now_mx, to_mx

from . import db

CLAVE_TOKEN = "wa_bot_token"
CLAVE_GRUPO = "wa_grupo_eccsita_id"
CLAVE_CAPTURA = "wa_grupo_captura"

MAX_ID = 120          # HUB_WhatsappEntrante.IdMensaje
MAX_CHAT = 80         # .ChatId
MAX_TELEFONO = 20     # .Telefono
MAX_NOMBRE = 120      # .Nombre
MAX_TEXTO = 2000      # .Texto
MAX_AUTOR = 80        # HUB_GrupoMensajes.AutorId

# WhatsApp puede mandar un LID (`...@lid`) en vez del telefono. OpenWA lo
# resuelve, pero es una llamada HTTP: se guarda el resultado una hora para no
# pedirlo en cada mensaje del mismo chat.
_CACHE_LID = {}
LID_TTL = 3600


def _token_configurado():
    """Valor de `wa_bot_token` en HUB_Config ("" si no existe o la BD falla)."""
    try:
        valores = db.get_config_values([CLAVE_TOKEN])
    except Exception:
        return ""
    return (valores.get(CLAVE_TOKEN) or "").strip()


def _mismo_token(recibido, esperado):
    """Comparacion en tiempo constante (no filtra cuantos caracteres coinciden)."""
    try:
        return hmac.compare_digest(str(recibido or "").encode("utf-8"),
                                   str(esperado or "").encode("utf-8"))
    except Exception:
        return False


# ─── Extraccion tolerante del cuerpo ─────────────────────────────────────────
def _candidato(cuerpo):
    """
    El mensaje suele venir dentro de `data`/`payload`, pero no siempre. Se
    devuelve el diccionario que mas se parece a un mensaje; si no hay, el
    propio cuerpo.
    """
    if not isinstance(cuerpo, dict):
        return {}
    for clave in ("data", "payload", "message"):
        hijo = cuerpo.get(clave)
        if isinstance(hijo, dict) and any(
                k in hijo for k in ("body", "text", "from", "chatId", "fromMe")):
            return hijo
    return cuerpo


def _buscar(msg, claves):
    """Primer valor no vacio de `claves`, mirando tambien `_data` (whatsapp-web.js)."""
    for origen in (msg, msg.get("_data") if isinstance(msg.get("_data"), dict) else {}):
        for clave in claves:
            valor = origen.get(clave)
            if valor not in (None, "", [], {}):
                return valor
    return None


def _texto(valor, limite):
    """Cadena recortada al ancho de la columna (None si no hay nada)."""
    if valor is None:
        return None
    if isinstance(valor, dict):
        valor = valor.get("_serialized") or valor.get("id") or ""
    texto = str(valor).strip()
    return texto[:limite] if texto else None


def _verdadero(msg, claves):
    valor = _buscar(msg, claves)
    if isinstance(valor, str):
        return valor.strip().lower() in ("1", "true", "yes", "si", "sí")
    return bool(valor)


def _telefono(chat_id):
    """Los digitos del chat (`521812...@c.us` -> `521812...`)."""
    if not chat_id:
        return None
    digitos = "".join(c for c in str(chat_id).split("@")[0] if c.isdigit())
    return digitos[:MAX_TELEFONO] or None


def _fecha(valor):
    """
    `timestamp` de OpenWA suele ser epoch en segundos (a veces milisegundos, a
    veces ISO). Si no se entiende, se usa la hora de Monterrey de ahora. Nunca
    se escribe una fecha absurda: fuera de 2000-2100 se descarta.
    """
    try:
        if isinstance(valor, str) and not valor.strip().isdigit():
            dt = datetime.fromisoformat(valor.strip().replace("Z", "+00:00"))
        else:
            num = float(valor)
            if num > 1e11:                 # milisegundos
                num /= 1000.0
            dt = datetime.fromtimestamp(num, tz=timezone.utc)
        fecha = to_mx(dt)
        if 2000 <= fecha.year <= 2100:
            return fecha
    except Exception:
        pass
    return now_mx()


def _id_mensaje(msg):
    valor = _buscar(msg, ("id", "messageId", "msgId"))
    if isinstance(valor, dict):
        valor = valor.get("_serialized") or valor.get("id")
    return _texto(valor, MAX_ID)


def _chat_id(msg):
    valor = _buscar(msg, ("chatId", "chat_id", "from", "author"))
    if valor is None:
        chat = msg.get("chat")
        if isinstance(chat, dict):
            valor = chat.get("id") or chat.get("_serialized")
    if isinstance(valor, dict):
        valor = valor.get("_serialized") or valor.get("id")
    return _texto(valor, MAX_CHAT)


def _nombre(msg):
    valor = _buscar(msg, ("notifyName", "senderName", "sender_name",
                          "pushname", "pushName", "nombre", "name"))
    if valor is None:
        # En los grupos OpenWA pone el nombre del autor dentro de `contact`.
        contacto = msg.get("contact")
        if isinstance(contacto, dict):
            valor = contacto.get("pushName") or contacto.get("name")
    if valor is None:
        chat = msg.get("chat")
        if isinstance(chat, dict):
            valor = chat.get("name")
    if valor is None:
        # Ultimo recurso: el author/participant. Antes quedaba NULL y la
        # cronica pintaba "(sin nombre)" aunque el autor fuera identificable.
        valor = _autor(msg)
    return _texto(valor, MAX_NOMBRE)


def _autor(msg):
    """Quien manda en un grupo: `author`/`participant`, no el id del grupo."""
    valor = _buscar(msg, ("author", "participant", "sender", "from"))
    if isinstance(valor, dict):
        valor = valor.get("_serialized") or valor.get("id")
    return _texto(valor, MAX_AUTOR)


TIPOS = {"chat": "text", "ptt": "audio", "document": "document"}

# Tipos que pueden traer un archivo que una accion del bot usa.
TIPOS_CON_ARCHIVO = ("image", "document")


def _tipo(msg, texto):
    """text, image, sticker, audio, video, document (o `otro` si no se reconoce)."""
    valor = _buscar(msg, ("type", "mediaType", "messageType"))
    if isinstance(valor, dict):
        valor = valor.get("_serialized") or valor.get("id")
    tipo = str(valor or "").strip().lower()
    tipo = TIPOS.get(tipo, tipo)

    if tipo not in ("text", "image", "sticker", "audio", "video", "document"):
        mimetype = str(_buscar(msg, ("mimetype", "mimeType")) or "").lower()
        for prefijo, nombre in (("image/", "image"), ("audio/", "audio"),
                                ("video/", "video")):
            if mimetype.startswith(prefijo):
                tipo = nombre
                break
    if tipo == "document":
        # La foto del ticket puede llegar "como archivo" (sin comprimir): si el
        # MIME es de imagen, es una imagen para la accion.
        mimetype = str(_buscar(msg, ("mimetype", "mimeType")) or "").lower()
        if mimetype.startswith("image/"):
            tipo = "image"
    if tipo not in ("text", "image", "sticker", "audio", "video", "document"):
        tipo = "text" if texto else "otro"
    return tipo[:20]


def _extraer(cuerpo):
    """Normaliza el mensaje a las columnas de HUB_WhatsappEntrante."""
    msg = _candidato(cuerpo)
    chat_id = _chat_id(msg)
    texto = _texto(_buscar(msg, ("body", "text", "content", "caption")),
                   MAX_TEXTO)
    return {
        "id_mensaje": _id_mensaje(msg),
        "chat_id": chat_id,
        "telefono": _telefono_real(chat_id, _telefono(chat_id)),
        "nombre": _nombre(msg),
        "texto": texto,
        "fecha": _fecha(_buscar(msg, ("timestamp", "t", "time"))),
        "propio": _verdadero(msg, ("fromMe", "from_me")),
        "grupo": (_verdadero(msg, ("isGroup", "isGroupMsg", "isGroupChat"))
                  or str(chat_id or "").endswith("@g.us")),
        # Solo los usa la captura de ECCSita; el chat individual los ignora.
        "autor_id": _autor(msg),
        "autor_nombre": _nombre(msg),
        "tipo": _tipo(msg, texto),
    }


def _telefono_real(chat_id, telefono):
    """
    Telefono del chat; si WhatsApp mando un LID, lo resuelve con OpenWA.

    Nunca lanza: si OpenWA no contesta se devuelve el id tal cual y el bot
    atiende como desconocido, que es el peor caso aceptable.
    """
    chat = str(chat_id or "")
    if not chat.endswith("@lid"):
        return telefono
    cache = _CACHE_LID.get(chat)
    if cache and cache[1] > time.time():
        return cache[0] or telefono
    real = ""
    try:
        from openwa_client import telefono_de_contacto
        real = (telefono_de_contacto(chat) or "")[:MAX_TELEFONO]
    except Exception as exc:
        print(f"[wa_webhook] no se pudo resolver el LID {chat}: {exc}")
    _CACHE_LID[chat] = (real, time.time() + LID_TTL)
    return real or telefono


# ─── Guardado ────────────────────────────────────────────────────────────────
def _guardar(datos, crudo):
    """
    Inserta el mensaje y asegura la conversacion en UNA transaccion.
    Devuelve "guardado" o "duplicado".
    """
    conn = db.get_connection()
    try:
        with conn.cursor() as cur:
            if datos["id_mensaje"]:
                cur.execute(
                    "SELECT 1 FROM HUB_WhatsappEntrante WHERE IdMensaje = %s",
                    (datos["id_mensaje"],))
                if cur.fetchone():
                    return "duplicado"

            cur.execute(
                "INSERT INTO HUB_WhatsappEntrante "
                "(IdMensaje, ChatId, Telefono, Nombre, Texto, Fecha, "
                " Estado, IdUsuario, IdCliente, Crudo) "
                "VALUES (%s, %s, %s, %s, %s, %s, 'NUEVO', NULL, NULL, %s)",
                (datos["id_mensaje"], datos["chat_id"], datos["telefono"],
                 datos["nombre"], datos["texto"], datos["fecha"],
                 json.dumps(crudo, ensure_ascii=False)))

            # La conversacion nace en BOT; si ya existe solo se mueve `Ultima`
            # (el estado y la asignacion los decide una persona, no el mensaje).
            cur.execute(
                "MERGE HUB_WhatsappConversaciones AS t "
                "USING (SELECT %s AS ChatId) AS s ON t.ChatId = s.ChatId "
                "WHEN MATCHED THEN UPDATE SET Ultima = %s "
                "WHEN NOT MATCHED THEN INSERT (ChatId, Estado, Ultima) "
                "VALUES (%s, 'BOT', %s);",
                (datos["chat_id"], datos["fecha"],
                 datos["chat_id"], datos["fecha"]))
        conn.commit()
        return "guardado"
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        # 2601/2627: el indice unico atrapo una segunda entrega simultanea.
        mensaje = str(exc)
        if "2601" in mensaje or "2627" in mensaje:
            return "duplicado"
        raise
    finally:
        conn.close()


# ─── Captura del grupo de ECCSita ────────────────────────────────────────────
def _grupo_capturado(chat_id):
    """
    True solo si `chat_id` es exactamente el grupo configurado y la captura
    esta encendida (`wa_grupo_captura` ausente = encendida).
    """
    chat = str(chat_id or "").strip()
    if not chat.endswith("@g.us"):
        return False
    try:
        valores = db.get_config_values([CLAVE_GRUPO, CLAVE_CAPTURA])
    except Exception:
        return False
    grupo = (valores.get(CLAVE_GRUPO) or "").strip()
    if not grupo or chat != grupo:
        return False
    captura = valores.get(CLAVE_CAPTURA)
    if captura is not None and str(captura).strip().lower() in (
            "0", "false", "no", "off"):
        return False
    return True


def _capturar_grupo(datos, crudo):
    """Guarda el mensaje del grupo. Nunca lanza: el webhook necesita su 200."""
    if not datos.get("id_mensaje"):
        # Sin id no hay dedupe posible: se descarta en vez de llenar la tabla
        # de filas que OpenWA volvería a entregar.
        return "ignorado"
    try:
        from . import eccsita
        estado = eccsita.guardar_mensaje(datos, crudo)
    except Exception as exc:
        print(f"[wa_webhook] no se pudo guardar el mensaje de ECCSita: {exc}")
        return "error"
    if estado == "guardado":
        # Solo con el mensaje ya guardado: el roast no puede perder una
        # mencion por un fallo suyo, y la captura no puede fallar por el roast.
        _extraer_perfiles(datos)
    return estado


def _extraer_perfiles(datos):
    """
    Saca las menciones para el roast (`eccsita_perfiles.extraer`).

    Va en su propio try/except: si la extracción falla, el mensaje ya quedó
    guardado y OpenWA igual recibe su 200. El módulo vive en la raíz, así que
    se importa por nombre (igual que `wa_limites`).
    """
    try:
        import eccsita_perfiles
        conn = db.get_connection()
        try:
            guardadas = eccsita_perfiles.extraer(conn, datos)
        finally:
            conn.close()
        if guardadas:
            print(f"[wa_webhook] {guardadas} mención(es) para el roast")
    except Exception as exc:
        print(f"[wa_webhook] sin perfiles de ECCSita: {exc}")


# ─── Respuesta del bot ───────────────────────────────────────────────────────
def _estado_conversacion(chat_id):
    """Estado de la conversacion ('BOT', 'HUMANO', ...) o "" si no existe."""
    conn = db.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT Estado FROM HUB_WhatsappConversaciones WHERE ChatId = %s",
                (chat_id,))
            fila = cur.fetchone()
    finally:
        conn.close()
    return str(fila[0]).strip().upper() if fila and fila[0] else ""


def _guardar_salida(chat_id, telefono, texto):
    """Registra la respuesta del bot como mensaje de salida ya enviado."""
    conn = db.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO HUB_WhatsappEntrante "
                "(IdMensaje, ChatId, Telefono, Nombre, Texto, Estado, Direccion) "
                "VALUES (NULL, %s, %s, NULL, %s, 'ENVIADO', 'OUT')",
                (chat_id, telefono, (texto or "")[:MAX_TEXTO]))
        conn.commit()
    finally:
        conn.close()


def _adjunto(datos, usuario):
    """
    Descarga y guarda el archivo del mensaje, si lo trae y el autor esta
    registrado. Devuelve lo que da `wa_adjuntos.recibir` o None.

    Solo para usuarios registrados: un desconocido no puede disparar descargas.
    Nunca lanza: si OpenWA o el disco fallan, la accion pedira la foto otra vez.
    """
    if datos.get("tipo") not in TIPOS_CON_ARCHIVO:
        return None
    try:
        import wa_adjuntos
        return wa_adjuntos.recibir(datos, usuario)
    except Exception as exc:
        print(f"[wa_webhook] no se pudo recibir el adjunto: {exc}")
        return None


def _base_lista():
    """True si hay credenciales de BD (para no consultar en pruebas)."""
    try:
        import config_db
        return bool(str((config_db.load_db_config() or {}).get("password") or "").strip())
    except Exception:
        return False


def _accion_modulo(datos, usuario, adjunto):
    """
    Da un turno a reportes, remisiones y justificaciones de asistencia.

    Los tres comparten el mismo contrato (`pide`, `en_curso`, `atender`). Se
    prueban antes del ticket para que una foto de un reporte no termine como
    ticket de OxxoGas. Ningún fallo de un módulo tumba el mensaje.
    """
    import importlib
    texto = datos.get("texto") or ""
    for nombre in ("wa_reportes", "wa_remisiones", "wa_asistencia_acciones"):
        try:
            modulo = importlib.import_module(nombre)
        except Exception as exc:
            print(f"[wa_webhook] sin módulo {nombre}: {exc}")
            continue
        try:
            activo = False
            if hasattr(modulo, "en_curso") and _base_lista():
                activo = bool(modulo.en_curso(datos["chat_id"]))
            pide = bool(getattr(modulo, "pide", lambda _t: False)(texto))
            if not (activo or pide):
                continue
            try:
                respuesta = modulo.atender(datos, persona=usuario,
                                           adjunto=adjunto)
            except TypeError:
                respuesta = modulo.atender(datos, persona=usuario)
            if respuesta:
                return respuesta
        except Exception as exc:
            print(f"[wa_webhook] {nombre} falló y se ignora: {exc}")
    return None


def _odometro(datos, usuario, adjunto):
    """Foto con leyenda de kilómetros: lee el tablero y guarda la lectura."""
    if not adjunto or adjunto.get("error"):
        return None
    texto = (datos.get("texto") or "").lower()
    if not any(p in texto for p in ("km", "kilometr", "odometro", "odómetro")):
        return None
    if not str(adjunto.get("mime") or "").startswith("image/"):
        return None
    try:
        import wa_ocr
        import wa_bot
        lectura = wa_ocr.extraer_odometro(adjunto.get("ruta"))
        if not lectura:
            return ("No pude leer el odómetro en la foto. Escríbeme el número "
                    "tal como aparece en el tablero.")
        return wa_bot.responder(datos["chat_id"], datos["telefono"],
                                str(lectura))
    except Exception as exc:
        print(f"[wa_webhook] sin lectura de odómetro: {exc}")
        return None


def _respuesta(datos):
    """
    Arma la respuesta: primero la acción (fase 5), después las reglas.

    Devuelve `(texto, origen)` con origen `"accion"` o `"bot"`: el anti-spam
    de "misma respuesta hoy" solo aplica al bot. Una acción necesita poder
    repetir la misma pregunta (el folio, la foto) tantas veces como haga falta.

    Las acciones solo existen para usuarios registrados; los demás siguen
    atendidos por `wa_bot`, igual que antes.
    """
    try:
        import wa_acciones
        import wa_bot
        usuario = wa_acciones.persona(datos.get("telefono"))
        if usuario:
            # Otra consulta en medio de una acción: se cancela la acción y el
            # bot contesta lo nuevo. Sin esto, «busca el manual del PLC»
            # terminaba como respuesta del folio o de la foto.
            if wa_bot.pide_otra_consulta(datos.get("texto")):
                try:
                    wa_acciones.cancelar(datos["chat_id"])
                except Exception:
                    pass
                if _base_lista():
                    for modulo in ("wa_reportes", "wa_remisiones",
                                   "wa_asistencia_acciones"):
                        try:
                            import importlib
                            importlib.import_module(modulo).cancelar(
                                datos["chat_id"])
                        except Exception:
                            pass
                return wa_bot.responder(datos["chat_id"], datos["telefono"],
                                        datos["texto"]), "bot"
            adjunto = _adjunto(datos, usuario)

            # Impresion de PDF en impresora Canon de la oficina
            try:
                import wa_impresion
                texto_msg = datos.get("texto") or ""
                adjunto_es_pdf = (adjunto is not None
                                  and adjunto.get("mime") == "application/pdf"
                                  and not adjunto.get("error"))

                # Caso 1: PDF con caption de impresion -> imprimir inmediatamente
                if adjunto_es_pdf and wa_impresion.es_intencion_imprimir(texto_msg):
                    resultado = wa_impresion.imprimir(adjunto["ruta"])
                    if adjunto.get("id"):
                        import wa_adjuntos
                        wa_adjuntos.marcar_usado(adjunto["id"])
                    if resultado["ok"]:
                        wa_impresion.registrar_impresion(
                            datos["chat_id"], usuario.get("id"),
                            adjunto.get("nombre"), True)
                        return ("Imprimiendo el PDF en la impresora de la "
                                "oficina. En un momento estara listo.", "accion")
                    else:
                        wa_impresion.registrar_impresion(
                            datos["chat_id"], usuario.get("id"),
                            adjunto.get("nombre"), False, resultado["error"])
                        return ("No pude imprimir el PDF. "
                                + (resultado["error"] or "Error desconocido"),
                                "accion")

                # Caso 2: mensaje "imprimeme" sin adjunto -> buscar ultimo PDF
                if (adjunto is None
                        and wa_impresion.es_intencion_imprimir(texto_msg)):
                    ultimo = wa_impresion.ultimo_pdf(datos["chat_id"])
                    if ultimo and ultimo.get("ruta"):
                        resultado = wa_impresion.imprimir(ultimo["ruta"])
                        if ultimo.get("id"):
                            import wa_adjuntos
                            wa_adjuntos.marcar_usado(ultimo["id"])
                        if resultado["ok"]:
                            wa_impresion.registrar_impresion(
                                datos["chat_id"], usuario.get("id"),
                                ultimo.get("nombre"), True)
                            return ("Imprimiendo el PDF en la impresora de la "
                                    "oficina. En un momento estara listo.",
                                    "accion")
                        else:
                            wa_impresion.registrar_impresion(
                                datos["chat_id"], usuario.get("id"),
                                ultimo.get("nombre"), False, resultado["error"])
                            return ("No pude imprimir el PDF. "
                                    + (resultado["error"] or "Error desconocido"),
                                    "accion")
                    else:
                        return ("No tengo un PDF reciente para imprimir. "
                                "Enviamelo primero y luego dime 'imprimelo'.",
                                "accion")
            except Exception as exc:
                print(f"[wa_webhook] impresion fallo y se ignora: {exc}")

            respuesta = _accion_modulo(datos, usuario, adjunto)
            if respuesta:
                return respuesta, "accion"
            respuesta = _odometro(datos, usuario, adjunto)
            if respuesta:
                return respuesta, "accion"
            respuesta = wa_acciones.atender(datos, persona=usuario,
                                            adjunto=adjunto)
            if respuesta:
                return respuesta, "accion"
    except Exception as exc:
        print(f"[wa_webhook] la accion fallo y se ignora: {exc}")
    import wa_bot
    texto = wa_bot.responder(datos["chat_id"], datos["telefono"],
                             datos["texto"])
    # Si el bot devuelve una imagen/GIF (tupla de 3 elementos con True al inicio),
    # la pasamos directo sin envolver en otra tupla
    if isinstance(texto, tuple) and len(texto) == 3 and texto[0] is True:
        return texto
    # La solicitud de vale corre dentro de las reglas, pero es una acción: su
    # pregunta se puede repetir y no debe caer en el anti-spam de "misma
    # respuesta hoy". Sin esto, el primer «solicitar vale» del día salía, pero
    # el segundo se quedaba sin respuesta.
    origen = "bot"
    try:
        import wa_vales_solicitud
        if (wa_vales_solicitud.pide(datos.get("texto"))
                or wa_vales_solicitud.en_curso(datos["chat_id"])):
            origen = "accion"
    except Exception:
        pass
    return texto, origen


def _es_intento_galeria(texto):
    """El worker de fotos responde los comandos de galería; aquí se calla."""
    try:
        import wa_fotos_gallery
        return wa_fotos_gallery.es_intento_galeria(texto)
    except Exception:
        return False


def _contestarbot(datos):
    """
    Contesta el mensaje si el chat sigue en BOT. Nunca lanza: el webhook ya
    guardo el mensaje y OpenWA solo necesita su 200.
    """
    try:
        if _es_intento_galeria(datos.get("texto")):
            return
        if _estado_conversacion(datos["chat_id"]) != "BOT":
            return
        # Tope por hora (chat y sesion). Si ya se llego, el mensaje queda
        # guardado para que lo vea una persona y el bot se queda callado.
        import wa_limites
        permitido, motivo = wa_limites.puede_responder(datos["chat_id"])
        if not permitido:
            print(f"[wa_webhook] no se contesta {datos['chat_id']}: "
                  f"limite por hora alcanzado ({motivo}); queda para una persona")
            return
        from openwa_client import enviar_texto, enviar_imagen

        respuesta, origen = _respuesta(datos)
        if not respuesta:
            return

        # Respuesta de cámara/GIF: tupla (True, bytes, mimetype)
        if isinstance(respuesta, tuple) and len(respuesta) == 3 and respuesta[0] is True:
            _, img_bytes, mimetype = respuesta
            nombre = "camara.jpg" if mimetype == "image/jpeg" else "camara.gif"
            caption = f"Cámara {datos.get('texto', '').split()[1] if datos.get('texto') else ''}".strip()
            ok, detalle = enviar_imagen(datos["chat_id"], img_bytes, nombre, caption, mimetype)
            if not ok:
                print(f"[wa_webhook] no se pudo enviar imagen/GIF: {detalle}")
            return

        # Respuesta de texto normal
        if origen == "bot":
            try:
                import wa_envios
                if wa_envios.repetido(datos["chat_id"], respuesta,
                                      conn=db.get_connection()):
                    print("[wa_webhook] respuesta repetida hoy; no se envía")
                    return
            except Exception:
                pass
        ok, detalle = enviar_texto(datos["chat_id"], respuesta)
        if not ok:
            print(f"[wa_webhook] no se pudo enviar la respuesta: {detalle}")
            return
        _guardar_salida(datos["chat_id"], datos["telefono"], respuesta)
    except Exception as exc:
        print(f"[wa_webhook] el bot fallo y se ignora: {exc}")


# ─── Entrada ─────────────────────────────────────────────────────────────────
def atender(handler, token):
    """
    Atiende `POST /api/wa/entrante/<token>`. Siempre responde (200 normal, 404
    token malo) y nunca deja escapar una excepcion.
    """
    esperado = _token_configurado()
    if not esperado or not _mismo_token(token, esperado):
        # 404, no 401: no se revela que la ruta existe.
        handler._json({"ok": False}, 404)
        return

    try:
        crudo = handler._read_json()
        datos = _extraer(crudo)

        if not datos["chat_id"]:
            handler._json({"ok": True, "estado": "sin_chat"}, 200)
            return
        if datos["propio"]:
            handler._json({"ok": True, "estado": "ignorado"}, 200)
            return
        if datos["grupo"]:
            # De todos los grupos solo se escucha ECCSita, y ese no se contesta.
            if _grupo_capturado(datos["chat_id"]):
                estado = _capturar_grupo(datos, crudo)
            else:
                estado = "ignorado"
            handler._json({"ok": True, "estado": estado}, 200)
            return

        estado = _guardar(datos, crudo)
        if estado == "guardado":
            # Despues de guardar: si el chat esta en BOT, el bot contesta.
            # Va envuelto para que un fallo del bot no rompa el webhook.
            _contestarbot(datos)
        handler._json({"ok": True, "estado": estado}, 200)
    except Exception:
        # OpenWA reintenta si no recibe 200. El cuerpo ya pudo quedar guardado o
        # no, pero un error aqui no debe tumbar la entrega de los siguientes.
        try:
            handler._json({"ok": False}, 200)
        except Exception:
            pass
