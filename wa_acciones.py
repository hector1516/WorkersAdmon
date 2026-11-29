"""
wa_acciones.py — acciones del bot de WhatsApp que escriben en Field
==================================================================

Lo que el usuario hace por WhatsApp tiene que quedar **igual** que si lo
hubiera hecho en la app: mismas tablas, mismas validaciones, mismo
`IdUsuario` (resuelto por teléfono) y los mismos efectos.

Fase 5: registrar un ticket de OxxoGas con una foto.

Flujo (una fila de `HUB_BotAcciones` guarda en qué paso va el chat):

    foto  ->  folio  ->  estación  ->  resumen + «sí»  ->  se guarda

- Se activa cuando un usuario registrado manda una foto, o cuando escribe
  «registrar ticket».
- «no» / «cancelar» en cualquier paso cancela y no toca nada.
- La confirmación es explícita: sin «sí» no se escribe en Field.
- El ticket se inserta con `api.vales_tickets.registrar_ticket`, el mismo
  camino que usa `POST /tickets` de Field, así que las reglas (folio único,
  vale opcional que se cierra, cliente y descripción heredados del vale) son
  las mismas. El cierre del vale lo hace `cerrar_vale` dentro del insertador:
  aquí no hay SQL paralelo.
- Si la persona no dictó vale, se propone el vale APROBADO/GENERADO más
  reciente de su vehículo que no tenga ticket. Se ve en el resumen y solo se
  vincula con el «sí» de la confirmación.
- Si la lectura de la foto falló, «reintentar» vuelve a leer la MISMA foto ya
  guardada; no se pide otra.
- Los avisos son los que ya existen: el push del ticket lo reparte
  `notif_dispatch.detectar_tickets_oxxogas` al ver la fila nueva en
  `HUB_OxxoGasTickets`, y el aviso de Telegram se pide igual que en Field.

Contrato:

    atender(datos, persona=None, adjunto=None, conn=None) -> str | None
    persona(telefono) -> dict | None

`datos` es lo que arma `panel/wa_webhook._extraer` (`chat_id`, `telefono`,
`texto`, `tipo`). `adjunto` es lo que devuelve `wa_adjuntos.recibir`.
`None` significa "no hay acción": el webhook sigue con `wa_bot.responder`.

Cualquier fallo de base se traga aquí: el mensaje ya quedó guardado y el
webhook tiene que responder 200.
"""
import json
import os
import re
import unicodedata

from tz_mx import now_mx

from api.vales_tickets import registrar_ticket

ACCION = "ticket_oxxogas"

PASO_FOTO = "foto"
PASO_FOLIO = "folio"
PASO_ESTACION = "estacion"
PASO_CONFIRMAR = "confirmar"
PASO_HECHO = "hecho"
PASO_CANCELADO = "cancelado"
PASO_DUPLICADO = "duplicado"
PASO_ERROR = "error"

# Un paso final deja la fila como bitácora y el chat sin acción en curso.
FINALES = frozenset({PASO_HECHO, PASO_CANCELADO, PASO_DUPLICADO, PASO_ERROR})

# Una conversación a medias de hace más de esto ya no es la misma intención.
VIGENCIA_HORAS = 2

MAX_TEXTO = 800
MAX_ESTACION = 80
MAX_FOLIO = 20

# ─── Textos ──────────────────────────────────────────────────────────────────
TEXTO_FOTO = ("Con gusto te registro el ticket de OxxoGas. "
              "Mándame la foto del ticket, donde vengan el folio y la estación.")
TEXTO_FOLIO = ("No pude leer el folio en la foto. ¿Me lo pasas? "
               "Son los números que están junto al código de barras. "
               "Si quieres, escribe «reintentar» y vuelvo a leer la misma foto.")
TEXTO_ESTACION = ("Tampoco alcancé a leer la estación. ¿En qué estación "
                  "cargaste? Escríbela como viene en el ticket. "
                  "O escribe «reintentar» para volver a leer la foto.")
TEXTO_CANCELADO = "Cancelé el registro del ticket. No se guardó nada."
TEXTO_NO_IMAGEN = ("Para el ticket necesito una imagen del comprobante "
                   "(JPG o PNG). Ese archivo no lo puedo usar como foto.")
TEXTO_GRANDE = ("La foto pasa de 10 MB y no la puedo bajar. Mándala otra vez "
                "más chica o compártela como foto, no como archivo.")
TEXTO_FOTO_OTRA_VEZ = ("No pude abrir la foto que tenía guardada. "
                       "Mándamela de nuevo, por favor.")
TEXTO_SIN_VEHICULO = ("No tienes un vehículo asignado en Field, así que no "
                      "puedo registrar el ticket a tu nombre. Pide que te "
                      "asignen uno y me lo vuelves a mandar.")
TEXTO_SIN_VALE = ("El vale #{vale} no existe. No guardé el ticket. "
                  "Revisa el número y volvemos a empezar.")
TEXTO_VALE_OTRO = ("El vale #{vale} es de otro vehículo, no del tuyo. "
                   "No guardé el ticket.")
TEXTO_NO_GUARDE = "No pude guardar el ticket: {motivo} No se registró nada."
TEXTO_REINTENTAR_SIN_FOTO = ("No tengo la foto guardada en esta conversación, "
                             "así que no hay nada que volver a leer. "
                             "Mándamela de nuevo, por favor.")
TEXTO_REINTENTAR_FALLO = ("Volví a leer la misma foto y no encontré el folio "
                          "ni la estación.")

AFIRMATIVOS = frozenset({
    "si", "sí", "confirmo", "confirmar", "correcto", "va", "ok", "okay",
    "dale", "adelante", "guardalo", "guárdalo", "guardar",
})
NEGATIVOS = frozenset({
    "no", "cancelar", "cancela", "cancelalo", "nel", "mejor no",
    "no gracias", "no, gracias",
})

# Verbos de alta: "registrar ticket" sí es una acción; "mis tickets" es una
# consulta y la sigue contestando `wa_bot`.
VERBOS_ALTA = ("registrar", "registra", "subir", "sube", "cargar", "carga",
               "capturar", "captura", "alta")

RE_FOLIO = re.compile(r"folio\s*[:#-]?\s*([A-Za-z0-9]{4,20})", re.IGNORECASE)
RE_ESTACION = re.compile(r"estaci[oó]n\s*[:#-]?\s*([^\n]{2,80})",
                         re.IGNORECASE)
RE_VALE = re.compile(r"vale\s*[:#-]?\s*(\d{1,10})", re.IGNORECASE)
RE_NUMERO = re.compile(r"^[\d\s,.-]{4,20}$")

# «reintentar» solo tiene sentido cuando ya hay una foto guardada.
REINTENTAR = frozenset({
    "reintentar", "reintenta", "reintento", "reintenta ocr", "reintenta la foto",
    "otra vez", "volver a leer", "vuelve a leer", "leer otra vez",
    "lee otra vez", "intenta de nuevo", "intentalo de nuevo",
})


def _log(mensaje):
    print(f"[wa_acciones] {mensaje}", flush=True)


# ─── Utilidades ──────────────────────────────────────────────────────────────
def _normalizar(texto):
    """Minúsculas, sin acentos, espacios colapsados y sin signos al borde."""
    txt = unicodedata.normalize("NFD", str(texto or "").lower())
    txt = "".join(c for c in txt if unicodedata.category(c) != "Mn")
    txt = " ".join(txt.split())
    return txt.strip(" .!¡?¿,;:")


def _texto(valor, limite=MAX_TEXTO):
    txt = str(valor if valor is not None else "").strip()
    return txt[:limite] if txt else ""


def _id_usuario(persona):
    """`HUB_Users.Id` de la persona, o None."""
    if not isinstance(persona, dict):
        return None
    try:
        valor = int(persona.get("id"))
    except (TypeError, ValueError):
        return None
    return valor if valor > 0 else None


def _resolver_persona(telefono):
    """
    Usuario registrado que escribe desde ese teléfono, o None.

    Es la misma resolución que usa el resto del bot: los últimos 10 dígitos
    contra `HUB_UsuariosWhatsapp` (vía `wa_bot.identificar`). Un desconocido
    nunca entra a una acción.
    """
    try:
        import wa_bot
        return wa_bot.identificar(telefono)
    except Exception as exc:
        _log(f"no se pudo resolver el teléfono: {exc}")
        return None


def persona(telefono):
    """Alias público de la resolución por teléfono (lo usa el webhook)."""
    return _resolver_persona(telefono)


def _es_cancelar(norm):
    return norm in NEGATIVOS or norm.startswith("cancel")


def _afirmativo(norm):
    if not norm:
        return False
    if norm in AFIRMATIVOS:
        return True
    return norm.startswith("si ") or norm.startswith("confirmo")


def _pide_registrar(norm):
    """«registrar ticket», «subir ticket», «alta de ticket»..."""
    if "ticket" not in norm:
        return False
    return any(verbo in norm.split() for verbo in VERBOS_ALTA)


def _quiere_reintentar(norm):
    """True si el mensaje pide volver a leer la misma foto."""
    if not norm:
        return False
    return norm in REINTENTAR or norm.startswith("reintent")


def _ocr(ruta):
    """
    Lectura de la foto por la misma vía que Field (`wa_ocr.extraer`).

    Es una función aparte para que se pueda doblar en las pruebas sin cargar
    la IA y para que el reintento use exactamente el mismo lector.
    """
    try:
        import wa_ocr
        return wa_ocr.extraer(ruta) or {}
    except Exception as exc:
        _log(f"sin OCR del ticket: {exc}")
        return {}


def _imagen(adjunto):
    """True si el adjunto se puede usar como foto del ticket."""
    if not isinstance(adjunto, dict) or adjunto.get("error"):
        return False
    mime = str(adjunto.get("mime") or "").lower()
    return mime.startswith("image/")


def _adjunto_limpio(adjunto):
    """Solo lo que se guarda en el JSON del estado (nunca los bytes)."""
    return {
        "id": adjunto.get("id"),
        "ruta": _texto(adjunto.get("ruta"), 400),
        "mime": _texto(adjunto.get("mime"), 100),
        "nombre": _texto(adjunto.get("nombre"), 200),
        "bytes": adjunto.get("bytes") or 0,
    }


def _leer_datos(texto):
    """
    Saca folio, estación y vale del mensaje, sin exigir un formato exacto.

    Un mensaje que es solo un número, cuando el bot ya pidió el folio, es el
    folio: nadie escribe «folio 12345» después de que se lo pidieron.
    """
    datos = {}
    crudo = _texto(texto)
    if not crudo:
        return datos

    m = RE_FOLIO.search(crudo)
    if m:
        datos["folio"] = m.group(1)[:MAX_FOLIO]
    elif RE_NUMERO.match(crudo):
        datos["folio"] = re.sub(r"\D", "", crudo)[:MAX_FOLIO] or ""

    m = RE_ESTACION.search(crudo)
    if m:
        estacion = re.split(r"\bfolio\b", m.group(1), flags=re.IGNORECASE)[0]
        datos["estacion"] = _texto(estacion, MAX_ESTACION).strip(" .,;-")

    m = RE_VALE.search(crudo)
    if m:
        datos["vale"] = int(m.group(1))

    return {k: v for k, v in datos.items() if v not in ("", None)}


def _siguiente(datos):
    if not datos.get("adjunto"):
        return PASO_FOTO
    if not datos.get("folio"):
        return PASO_FOLIO
    if not datos.get("estacion"):
        return PASO_ESTACION
    return PASO_CONFIRMAR


def _pregunta(paso, datos):
    if paso == PASO_FOTO:
        return TEXTO_FOTO
    if paso == PASO_FOLIO:
        return TEXTO_FOLIO
    if paso == PASO_ESTACION:
        return TEXTO_ESTACION
    return _resumen(datos)


def _resumen(datos):
    lineas = ["Voy a registrar este ticket:", ""]
    lineas.append(f"Folio: {datos.get('folio') or '(falta)'}")
    lineas.append(f"Estación: {datos.get('estacion') or '(falta)'}")
    vehiculo = datos.get("vehiculo") or {}
    marca = " ".join(
        parte for parte in (str(vehiculo.get("marca") or "").strip(),
                            str(vehiculo.get("placas") or "").strip())
        if parte)
    if marca:
        lineas.append(f"Vehículo: {marca}")
    if datos.get("vale"):
        lineas.append(f"Vale: #{datos['vale']}")
        propuesto = datos.get("vale_propuesto") or {}
        if propuesto and str(propuesto.get("id")) == str(datos["vale"]):
            lineas.append(
                f"  ({_dinero(propuesto.get('monto'))} del "
                f"{_fecha_corta(propuesto.get('fecha'))}; se vincula y se "
                "cierra si respondes «sí»)")
    lineas.append("Foto: recibida")
    lineas.append("")
    lineas.append("Responde «sí» para guardarlo o «no» para cancelar.")
    return "\n".join(lineas)


# ─── Estado de la conversación ───────────────────────────────────────────────
def _conexion():
    """Conexión compartida del hilo (NO cerrar). Los tests la doblan."""
    import eccsa_db
    return eccsa_db.get_connection()


def _leer_estado(chat_id, conn=None):
    """
    Fila más reciente del chat, si sigue viva. Devuelve
    `{"id", "paso", "datos", "chat_id", "id_usuario"}` o None.
    """
    conexion = conn if conn is not None else _conexion()
    with conexion.cursor(as_dict=True) as cur:
        # Se filtra por `Accion`: la tabla es compartida con la solicitud de
        # vales (`wa_vales_solicitud`) y sin el filtro un chat a medias de una
        # acción se leería como si fuera de la otra.
        cur.execute(
            "SELECT TOP 1 Id, ChatId, IdUsuario, Paso, Datos "
            "FROM HUB_BotAcciones WHERE ChatId = %s AND Accion = %s "
            f"AND Actualizado >= DATEADD(HOUR, -{int(VIGENCIA_HORAS)}, GETDATE()) "
            "ORDER BY Id DESC", (chat_id, ACCION))
        fila = cur.fetchone()
    if not fila:
        return None
    paso = str(fila.get("Paso") or "").strip().lower()
    if paso in FINALES:
        return None
    try:
        datos = json.loads(fila.get("Datos") or "{}")
    except Exception:
        datos = {}
    if not isinstance(datos, dict):
        datos = {}
    return {"id": fila.get("Id"), "paso": paso, "datos": datos,
            "chat_id": fila.get("ChatId") or chat_id,
            "id_usuario": fila.get("IdUsuario")}


def _escribir_estado(chat_id, id_usuario, paso, datos, conn=None,
                     estado_id=None):
    """Crea o actualiza la fila del chat. Devuelve su Id (o None)."""
    conexion = conn if conn is not None else _conexion()
    cuerpo = json.dumps(datos or {}, ensure_ascii=False, default=str)
    with conexion.cursor() as cur:
        if estado_id:
            cur.execute(
                "UPDATE HUB_BotAcciones SET Paso = %s, Datos = %s, "
                "Actualizado = GETDATE() WHERE Id = %s",
                (paso, cuerpo, estado_id))
            nuevo = estado_id
        else:
            cur.execute(
                "INSERT INTO HUB_BotAcciones "
                "(ChatId, IdUsuario, Accion, Paso, Datos, Creado, Actualizado) "
                "VALUES (%s, %s, %s, %s, %s, GETDATE(), GETDATE()); "
                "SELECT CAST(SCOPE_IDENTITY() AS INT) AS new_id;",
                (chat_id, id_usuario, ACCION, paso, cuerpo))
            fila = cur.fetchone()
            nuevo = None
            if fila:
                nuevo = fila.get("new_id") if isinstance(fila, dict) else fila[0]
    conexion.commit()
    return nuevo


def _cerrar(estado, paso, resultado, texto, datos, conn):
    """Deja la fila en un paso final con el resultado y devuelve el texto."""
    datos = dict(datos or {})
    datos["resultado"] = resultado
    datos["cerrado"] = now_mx().strftime("%Y-%m-%d %H:%M")
    try:
        _escribir_estado(estado.get("chat_id"), estado.get("id_usuario"),
                         paso, datos, conn, estado_id=estado.get("id"))
    except Exception as exc:
        _log(f"no se pudo cerrar la acción: {exc}")
    return texto


# ─── Consultas de apoyo (mismo camino que la app) ────────────────────────────
def _vehiculo(id_usuario, conn=None):
    """Auto asignado, por la misma consulta que el kilometraje."""
    try:
        import wa_bot
        conexion = conn if conn is not None else _conexion()
        return wa_bot.auto_asignado(conexion, id_usuario)
    except Exception as exc:
        _log(f"no se pudo leer el vehículo de {id_usuario}: {exc}")
        return None


# Vale que se puede vincular al ticket: el más reciente del vehículo que
# esté APROBADO o GENERADO y todavía no tenga ticket. Es la misma condición
# de `vales_abiertos` de Field, solo que acotada al vehículo y al más nuevo.
SQL_VALE_ABIERTO = """
    SELECT TOP 1 s.Id, s.IdAutomovil, s.IdCliente, s.MontoUnit,
           s.FechaSolicitud, s.Estatus
    FROM HUB_SolicitudVales s
    WHERE s.IdAutomovil = %s
      AND s.IdTicketCierre IS NULL
      AND s.Estatus IN ('APROBADO', 'GENERADO')
      AND NOT EXISTS (SELECT 1 FROM HUB_OxxoGasTickets t
                      WHERE t.IdSolicitudVale = s.Id)
    ORDER BY s.FechaSolicitud DESC, s.Id DESC
"""

MESES_CORTOS = ("ene", "feb", "mar", "abr", "may", "jun",
                "jul", "ago", "sep", "oct", "nov", "dic")


def _fecha_corta(valor):
    """Fecha del vale en el resumen: «26 nov 2026»."""
    if isinstance(valor, str):
        return valor[:10]
    try:
        return f"{valor.day} {MESES_CORTOS[valor.month - 1]} {valor.year}"
    except (AttributeError, TypeError, IndexError):
        return str(valor or "")


def _dinero(valor):
    """Monto del vale en el resumen: «$500.00»."""
    try:
        return f"${float(valor or 0):,.2f}"
    except (TypeError, ValueError):
        return "$0.00"


def _vale_abierto(id_vehiculo, conn=None):
    """Vale APROBADO/GENERADO del vehículo que aún no tiene ticket, o None."""
    try:
        conexion = conn if conn is not None else _conexion()
        with conexion.cursor(as_dict=True) as cur:
            cur.execute(SQL_VALE_ABIERTO, (int(id_vehiculo),))
            return cur.fetchone()
    except Exception as exc:
        _log(f"no se pudo buscar un vale abierto del vehículo "
             f"{id_vehiculo}: {exc}")
        return None


def _vale_db(vale_id, conn=None):
    """El vale pedido, o None si no existe."""
    try:
        conexion = conn if conn is not None else _conexion()
        with conexion.cursor(as_dict=True) as cur:
            cur.execute(
                "SELECT Id, IdAutomovil, IdCliente, Descripcion, Estatus, "
                "IdTicketCierre FROM HUB_SolicitudVales WHERE Id = %s",
                (int(vale_id),))
            return cur.fetchone()
    except Exception as exc:
        _log(f"no se pudo leer el vale {vale_id}: {exc}")
        return None


def _folio_hoy(folio, id_usuario, conn=None):
    """El ticket de hoy con ese folio para ese usuario, o None."""
    try:
        conexion = conn if conn is not None else _conexion()
        with conexion.cursor(as_dict=True) as cur:
            cur.execute(
                "SELECT TOP 1 Id, FolioTicket, Estacion, FechaRegistro "
                "FROM HUB_OxxoGasTickets "
                "WHERE FolioTicket = %s AND IdUsuario = %s "
                "AND CAST(FechaRegistro AS DATE) = CAST(GETDATE() AS DATE) "
                "ORDER BY Id DESC", (folio, int(id_usuario)))
            return cur.fetchone()
    except Exception as exc:
        _log(f"no se pudo revisar el folio {folio}: {exc}")
        return None


def _leer_imagen(ruta):
    """Bytes del adjunto guardado; None si el archivo ya no está."""
    ruta = str(ruta or "").strip()
    if not ruta or not os.path.isfile(ruta):
        return None
    try:
        with open(ruta, "rb") as archivo:
            return archivo.read()
    except Exception as exc:
        _log(f"no se pudo leer {ruta}: {exc}")
        return None


def _insertar(datos, id_usuario, foto, conn):
    """
    Llama al insertador compartido y cierra la transacción.

    `registrar_ticket` es el mismo que usa `POST /tickets` de Field; aquí solo
    se pone el cursor, el commit y el rollback.
    """
    cur = None
    try:
        cur = conn.cursor(as_dict=True)
        ok, resultado = registrar_ticket(
            cur,
            folio=datos.get("folio"),
            estacion=datos.get("estacion"),
            imagen=foto,
            imagen_nombre=(datos.get("adjunto") or {}).get("nombre"),
            id_vehiculo=(datos.get("vehiculo") or {}).get("id"),
            id_usuario=id_usuario,
            descripcion="",
            id_cliente=datos.get("id_cliente"),
            id_solicitud_vale=datos.get("vale"),
        )
        if ok:
            conn.commit()
        else:
            conn.rollback()
        return ok, resultado
    except Exception as exc:
        _log(f"no se pudo insertar el ticket: {exc}")
        try:
            conn.rollback()
        except Exception:
            pass
        return False, "hubo un error al guardar."
    finally:
        if cur is not None:
            try:
                cur.close()
            except Exception:
                pass


def _marcar_usado(adjunto, conn):
    """Marca el adjunto como consumido. Nunca estorba al ticket."""
    try:
        import wa_adjuntos
        if isinstance(adjunto, dict) and adjunto.get("id"):
            wa_adjuntos.marcar_usado(adjunto["id"], conn)
    except Exception as exc:
        _log(f"sin marcar el adjunto: {exc}")


def _avisar(usuario, datos, foto):
    """Aviso de Telegram del ticket, igual que lo manda Field. Best effort."""
    try:
        from api.telegram_hub import alertar_ticket_oxxogas
        adjunto = datos.get("adjunto") or {}
        alertar_ticket_oxxogas(
            (usuario or {}).get("nombre") or "",
            datos.get("folio"), datos.get("folio"),
            (datos.get("vehiculo") or {}).get("id"),
            datos.get("id_cliente"), "",
            foto_bytes=foto, foto_nombre=adjunto.get("nombre"))
    except Exception as exc:
        _log(f"sin aviso de Telegram: {exc}")


# ─── Pasos del flujo ─────────────────────────────────────────────────────────
def _preparar(usuario, datos, conn):
    """
    Deja listos vehículo y vale antes de pedir la confirmación.

    Devuelve None si todo está en orden o el texto del problema. Es el punto
    donde se explica lo que la app diría con un 400: sin vehículo asignado o
    con un vale que no existe no se guarda nada. Si no se dictó vale, deja
    propuesto el más reciente del vehículo que siga abierto; el vínculo se
    confirma con el «sí» del resumen, igual que el resto del ticket.
    """
    if not datos.get("vehiculo"):
        vehiculo = _vehiculo(_id_usuario(usuario), conn)
        if not vehiculo:
            return TEXTO_SIN_VEHICULO
        datos["vehiculo"] = vehiculo
    if not datos.get("vale"):
        # Nadie dictó vale: se propone el del vehículo que sigue abierto. No se
        # vincula aquí; se pinta en el resumen y solo el «sí» lo confirma.
        candidato = _vale_abierto((datos["vehiculo"] or {}).get("id"), conn)
        if candidato and candidato.get("Id"):
            datos["vale"] = int(candidato["Id"])
            datos["vale_propuesto"] = {
                "id": int(candidato["Id"]),
                "monto": candidato.get("MontoUnit"),
                "fecha": candidato.get("FechaSolicitud"),
                "estatus": str(candidato.get("Estatus") or "").strip(),
            }
    if datos.get("vale"):
        propuesto = datos.get("vale_propuesto") or {}
        # El propuesto salió de `_vale_abierto` hace un momento, ya filtrado
        # por vehículo, estatus y sin ticket: solo se revalida el dictado.
        if str(propuesto.get("id")) != str(datos["vale"]):
            fila = _vale_db(datos["vale"], conn)
            if not fila:
                return TEXTO_SIN_VALE.format(vale=datos["vale"])
            auto = fila.get("IdAutomovil") if isinstance(fila, dict) else None
            try:
                ajeno = auto not in (None, "") and int(auto) != int(
                    datos["vehiculo"].get("id"))
            except (TypeError, ValueError):
                ajeno = False
            if ajeno:
                return TEXTO_VALE_OTRO.format(vale=datos["vale"])
    return None


def _leer_foto(datos, adjunto):
    """
    Completa folio y estación leyéndolos de la foto, como hace Field.

    Si la IA no los encuentra, se dejan vacíos y el flujo los pide a mano.
    """
    if not _imagen(adjunto) or (datos.get("folio") and datos.get("estacion")):
        return datos
    ruta = str(adjunto.get("ruta") or "").strip()
    if not ruta:
        return datos
    leido = _ocr(ruta)
    if leido.get("folio") and not datos.get("folio"):
        datos["folio"] = leido["folio"]
    if leido.get("estacion") and not datos.get("estacion"):
        datos["estacion"] = leido["estacion"]
    return datos


def _reintentar_ocr(datos):
    """
    Vuelve a leer la misma foto guardada y completa lo que falte.

    Devuelve `(datos, encontrado)`. No pide otra foto ni toca el estado: el
    flujo decide después qué preguntar con `_avanzar`.
    """
    adjunto = datos.get("adjunto") or {}
    if not _imagen(adjunto):
        return datos, False
    ruta = str(adjunto.get("ruta") or "").strip()
    if not ruta:
        return datos, False
    leido = _ocr(ruta)
    encontrado = False
    for campo in ("folio", "estacion"):
        if datos.get(campo):
            continue            # lo que ya se dijo a mano no se pisa
        valor = _texto(leido.get(campo), MAX_FOLIO if campo == "folio"
                       else MAX_ESTACION)
        if valor:
            datos[campo] = valor
            encontrado = True
    return datos, encontrado


def _avanzar(estado, usuario, datos, conn):
    """Guarda el avance y devuelve la siguiente pregunta (o el cierre)."""
    paso = _siguiente(datos)
    if paso == PASO_CONFIRMAR:
        problema = _preparar(usuario, datos, conn)
        if problema:
            return _cerrar(estado, PASO_ERROR, problema, problema, datos, conn)
    try:
        _escribir_estado(estado.get("chat_id"), _id_usuario(usuario), paso,
                         datos, conn, estado_id=estado.get("id"))
    except Exception as exc:
        _log(f"no se pudo guardar el paso {paso}: {exc}")
    return _pregunta(paso, datos)


def _iniciar(datos_mensaje, usuario, adjunto, texto, conn):
    """Arranca la acción: guarda la foto (si vino) y pide lo que falte."""
    chat_id = datos_mensaje.get("chat_id")
    estado = {"id": None, "paso": "", "datos": {},
              "chat_id": chat_id, "id_usuario": _id_usuario(usuario)}
    datos = _leer_datos(texto)
    if adjunto is not None:
        datos["adjunto"] = _adjunto_limpio(adjunto)
        datos = _leer_foto(datos, adjunto)
    return _avanzar(estado, usuario, datos, conn)


def _continuar(estado, usuario, texto, norm, adjunto, conn):
    """Sigue el flujo con lo que acaba de escribir o mandar la persona."""
    datos = dict(estado.get("datos") or {})

    if adjunto is not None:
        if adjunto.get("error"):
            return TEXTO_GRANDE
        if not _imagen(adjunto):
            return TEXTO_NO_IMAGEN
        datos["adjunto"] = _adjunto_limpio(adjunto)
        datos = _leer_foto(datos, adjunto)

    dicho = _leer_datos(texto)
    datos.update(dicho)
    if dicho.get("vale"):
        # Un vale dictado manda: la propuesta automática deja de aplicar.
        datos.pop("vale_propuesto", None)

    if _quiere_reintentar(norm) and estado.get("paso") in (
            PASO_FOTO, PASO_FOLIO, PASO_ESTACION):
        if not (datos.get("adjunto") or {}).get("ruta"):
            return TEXTO_REINTENTAR_SIN_FOTO
        datos, encontrado = _reintentar_ocr(datos)
        aviso = "" if encontrado else TEXTO_REINTENTAR_FALLO + "\n\n"
        return aviso + _avanzar(estado, usuario, datos, conn)

    # Si el bot acaba de pedir la estación, lo que llega es la estación: nadie
    # escribe «estación PEMEX» después de que se la pidieron.
    if estado.get("paso") == PASO_ESTACION and texto:
        if not _leer_datos(texto).get("estacion") and "folio" not in norm:
            crudo = _texto(texto, MAX_ESTACION).strip(" .,;-")
            if crudo:
                datos["estacion"] = crudo

    if estado.get("paso") == PASO_CONFIRMAR and _afirmativo(norm):
        return _ejecutar(estado, usuario, datos, conn)

    return _avanzar(estado, usuario, datos, conn)


def _ejecutar(estado, usuario, datos, conn):
    """
    Confirma y guarda. Antes de insertar repite las validaciones que importan:
    vehículo, vale y folio duplicado de hoy. Sin «sí» no se llega aquí.
    """
    id_usuario = _id_usuario(usuario)
    conexion = conn if conn is not None else _conexion()

    problema = _preparar(usuario, datos, conexion)
    if problema:
        return _cerrar(estado, PASO_ERROR, problema, problema, datos, conexion)

    previo = _folio_hoy(datos.get("folio"), id_usuario, conexion)
    if previo:
        if isinstance(previo, dict):
            ticket_id = previo.get("Id")
            estacion = str(previo.get("Estacion") or "").strip()
            cuando = str(previo.get("FechaRegistro") or "")[:16]
        else:
            ticket_id, estacion, cuando = previo, "", ""
        detalle = "".join((
            f", {estacion}" if estacion else "",
            f", {cuando}" if cuando else "",
        ))
        texto_dup = (f"El folio {datos.get('folio')} ya está registrado hoy "
                     f"para ti (ticket #{ticket_id}{detalle}). "
                     "No lo guardé otra vez.")
        return _cerrar(estado, PASO_DUPLICADO, texto_dup, texto_dup, datos,
                       conexion)

    foto = _leer_imagen((datos.get("adjunto") or {}).get("ruta"))
    if not foto:
        datos["adjunto"] = None
        try:
            _escribir_estado(estado.get("chat_id"), id_usuario, PASO_FOTO,
                             datos, conexion, estado_id=estado.get("id"))
        except Exception as exc:
            _log(f"no se pudo pedir la foto otra vez: {exc}")
        return TEXTO_FOTO_OTRA_VEZ

    ok, resultado = _insertar(datos, id_usuario, foto, conexion)
    if not ok:
        texto_error = TEXTO_NO_GUARDE.format(motivo=resultado)
        return _cerrar(estado, PASO_ERROR, str(resultado), texto_error, datos,
                       conexion)

    nuevo_id = resultado.get("id") if isinstance(resultado, dict) else resultado
    datos["ticket"] = nuevo_id
    _marcar_usado(datos.get("adjunto"), conexion)
    _avisar(usuario, datos, foto)
    texto_ok = (f"Quedó registrado el ticket {datos.get('folio')} "
                f"(#{nuevo_id}) en {datos.get('estacion')}. Ya aparece en tu "
                "historial de Field y el aviso llega igual que si lo hubieras "
                "capturado ahí.")
    return _cerrar(estado, PASO_HECHO, f"ticket #{nuevo_id} guardado",
                   texto_ok, datos, conexion)


# ─── Entrada ─────────────────────────────────────────────────────────────────
def cancelar(chat_id, conn=None):
    """
    Cierra la acción en curso sin escribir en Field.

    La usa el webhook cuando la persona pide otra consulta en medio del flujo:
    se cancela el ticket y el bot contesta lo nuevo. True si había acción.
    """
    try:
        estado = _leer_estado(chat_id, conn)
    except Exception as exc:
        _log(f"no se pudo leer la acción para cancelarla: {exc}")
        return False
    if not estado:
        return False
    _cerrar(estado, PASO_CANCELADO, "interrumpido por otra consulta",
            "", estado.get("datos") or {}, conn)
    return True


def atender(datos, persona=None, adjunto=None, conn=None):
    """
    Devuelve la respuesta de la acción, o None si no hay acción que atender.

    `persona` es la fila de `HUB_UsuariosWhatsapp`/`HUB_Users` ya resuelta.
    Si se omite, se resuelve por el teléfono. Un desconocido devuelve None
    siempre: las acciones solo escriben a nombre de alguien registrado.
    """
    datos = datos or {}
    chat_id = str(datos.get("chat_id") or "").strip()
    if not chat_id:
        return None

    usuario = persona if persona is not None else _resolver_persona(
        datos.get("telefono"))
    id_usuario = _id_usuario(usuario)
    if not id_usuario:
        return None

    if str(chat_id).endswith("@g.us"):
        return None

    texto = _texto(datos.get("texto"))
    norm = _normalizar(texto)

    try:
        estado = _leer_estado(chat_id, conn)

        if estado and _es_cancelar(norm):
            return _cerrar(estado, PASO_CANCELADO, "cancelado por la persona",
                           TEXTO_CANCELADO, estado.get("datos") or {}, conn)

        if estado:
            return _continuar(estado, usuario, texto, norm, adjunto, conn)

        if adjunto is not None:
            if adjunto.get("error"):
                return TEXTO_GRANDE
            if _imagen(adjunto):
                return _iniciar({"chat_id": chat_id}, usuario, adjunto, texto,
                                conn)
            if _pide_registrar(norm):
                return TEXTO_NO_IMAGEN
            return None

        if _pide_registrar(norm):
            return _iniciar({"chat_id": chat_id}, usuario, None, texto, conn)
    except Exception as exc:
        _log(f"la acción falló y se ignora: {exc}")
        return None

    return None
