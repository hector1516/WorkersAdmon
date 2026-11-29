"""
wa_asistencia_acciones.py — justificar un retardo o una falta por WhatsApp
=========================================================================

La asistencia se calcula sola desde la red: si el escáner no vio el equipo, el
día queda `AUSENTE` o `TARDE`. Corregir eso a mano es trabajo de un
administrador, así que este módulo **no toca la asistencia ya registrada**:
solo deja una SOLICITUD en estado `PENDIENTE` para que alguien la apruebe.

Tabla: `HUB_AsistenciaJustificaciones` (migración
`0080_asistencia_justificaciones.sql`). Una fila por solicitud:

    IdUsuario, Fecha (la que se justifica), Tipo (RETARDO | FALTA),
    Motivo, Estado ('PENDIENTE'), Origen ('WHATSAPP'), FechaSolicitud

Flujo (una fila de `HUB_BotAcciones` con `Accion = 'justificar_asistencia'`):

    fecha  ->  tipo (retardo o falta)  ->  motivo  ->  resumen + «sí»  ->  se guarda

- Se activa con «justificar retardo de ayer por <motivo>», «justificar falta»,
  «quiero justificar mi asistencia».
- «no» / «cancelar» en cualquier paso cancela y no toca la base.
- La confirmación es explícita: sin «sí» no se escribe nada.
- Solo usuarios registrados. En grupos no se atiende.
- La fecha no puede ser futura ni de hace más de 31 días.
- Si ya hay una solicitud PENDIENTE para esa fecha y tipo, no se duplica.

Contrato:

    atender(datos, persona=None, conn=None) -> str | None
    pide(texto) -> bool
    en_curso(chat_id, conn=None) -> bool
    cancelar(chat_id, conn=None) -> bool

`datos` es lo que arma `panel/wa_webhook._extraer` (`chat_id`, `telefono`,
`texto`, `tipo`). `None` significa "no hay acción": el bot sigue con sus
reglas. Cualquier fallo de base se traga aquí: el mensaje ya quedó guardado y
el webhook tiene que responder 200.

    python -m py_compile wa_asistencia_acciones.py
    python -m unittest tests.test_wa_asistencia_acciones -v
"""
import json
import re
import unicodedata
from datetime import date, timedelta

from tz_mx import now_mx

ACCION = "justificar_asistencia"

PASO_CAPTURA = "captura"
PASO_CONFIRMAR = "confirmar"
PASO_HECHO = "hecho"
PASO_CANCELADO = "cancelado"
PASO_DUPLICADO = "duplicado"
PASO_ERROR = "error"

FINALES = frozenset({PASO_HECHO, PASO_CANCELADO, PASO_DUPLICADO, PASO_ERROR})

VIGENCIA_HORAS = 2

TIPO_RETARDO = "RETARDO"
TIPO_FALTA = "FALTA"
TIPO_PENDIENTE = "PENDIENTE"
ORIGEN = "WHATSAPP"

MOTIVO_MIN = 3
MOTIVO_MAX = 500
MAX_FECHA_ATRAS = 31          # días hacia atrás que se pueden justificar
MAX_TEXTO = 800

# ─── Textos (sin emojis) ─────────────────────────────────────────────────────
TEXTO_FECHA = ("¿Qué día quieres justificar? Escríbeme «ayer», «hoy» o la "
               "fecha como 27/11/2026.")
TEXTO_FECHA_INVALIDA = ("No entendí la fecha. Escríbeme «ayer», «hoy» o una "
                        "fecha como 27/11/2026.")
TEXTO_FECHA_FUTURA = "No se puede justificar un día que todavía no pasa."
TEXTO_FECHA_VIEJA = ("Solo puedo levantar justificaciones de los últimos "
                     "{dias} días.")
TEXTO_TIPO = "¿Qué quieres justificar: un retardo o una falta?"
TEXTO_TIPO_INVALIDO = ("Dime si es un retardo (llegaste tarde) o una falta "
                       "(no asististe).")
TEXTO_MOTIVO = ("¿Cuál es el motivo? Escríbelo en al menos 3 caracteres, "
                "por ejemplo «cita médica» o «falla del transporte».")
TEXTO_MOTIVO_CORTO = "El motivo debe tener al menos 3 caracteres. ¿Me lo escribes completo?"
TEXTO_CANCELADO = "Cancelé la justificación. No se guardó nada."
TEXTO_NO_GUARDE = "No pude guardar la justificación: {motivo} No se registró nada."
TEXTO_DUPLICADO = ("Ya hay una justificación pendiente para el {fecha} por "
                   "{tipo_largo}. No levanté otra.")
TEXTO_SIN_INTENCION = ("Puedo levantar una justificación de retardo o falta. "
                       "Escríbeme «justificar retardo de ayer por <motivo>».")

AFIRMATIVOS = frozenset({
    "si", "sí", "confirmo", "confirmar", "correcto", "va", "ok", "okay",
    "dale", "adelante", "mandala", "mándala", "guardala", "guárdala",
})
NEGATIVOS = frozenset({
    "no", "cancelar", "cancela", "cancelalo", "nel", "mejor no",
    "no gracias", "no, gracias",
})

PALABRAS_FALTA = ("falta", "faltas", "ausencia", "ausencias", "faltaste",
                  "falte", "falté")
PALABRAS_RETARDO = ("retardo", "retardos", "retraso", "retrasos", "tarde",
                    "tardanza", "tardanzas")
VERBOS = ("justificar", "justifico", "justificacion", "justificación",
          "justifique", "justifiqué")

# «de ayer por tráfico», «del 27/11/2026 por cita».
RE_MOTIVO = re.compile(r"\bpor\b\s*[:\-]?\s*(.+)$", re.I)
RE_FECHA_NUM = re.compile(r"\b(\d{1,2})[/\-.](\d{1,2})(?:[/\-.](\d{2,4}))?\b")
RE_FECHA_ISO = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")


def _log(mensaje):
    print(f"[wa_asistencia_acciones] {mensaje}", flush=True)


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
    """Usuario registrado que escribe desde ese teléfono, o None."""
    try:
        import wa_bot
        return wa_bot.identificar(telefono)
    except Exception as exc:
        _log(f"no se pudo resolver el teléfono: {exc}")
        return None


def persona(telefono):
    """Alias público de la resolución por teléfono (lo usa el webhook)."""
    return _resolver_persona(telefono)


def _whatsapp_activo():
    """Interruptor `canal_whatsapp_activo`; ante cualquier fallo, activo."""
    try:
        import canales
        return canales.activo("whatsapp")
    except Exception:
        return True


def _afirmativo(norm):
    if not norm:
        return False
    if norm in AFIRMATIVOS:
        return True
    return norm.startswith("si ") or norm.startswith("confirmo")


def _es_cancelar(norm):
    return norm in NEGATIVOS or norm.startswith("cancel")


# ─── Intención, fecha y tipo ─────────────────────────────────────────────────
def pide(texto):
    """True si el mensaje pide justificar asistencia (retardo o falta)."""
    norm = _normalizar(texto)
    if not norm:
        return False
    palabras = set(norm.split())
    if not any(verbo in palabras or verbo in norm for verbo in VERBOS):
        return False
    return bool((set(PALABRAS_FALTA) | set(PALABRAS_RETARDO)) & palabras
                or "asistencia" in palabras)


def tipo_de(texto):
    """`RETARDO`, `FALTA` o None según lo que diga el mensaje."""
    norm = _normalizar(texto)
    palabras = set(norm.split())
    if set(PALABRAS_FALTA) & palabras or "no fui" in norm \
            or "no asisti" in norm:
        return TIPO_FALTA
    if set(PALABRAS_RETARDO) & palabras or "llegue tarde" in norm:
        return TIPO_RETARDO
    return None


def fecha_de(texto, hoy=None):
    """
    Fecha a justificar, o None si el mensaje no la dice.

    Acepta «hoy», «ayer», «antier», `27/11/2026`, `27/11` (año en curso) y
    `2026-11-27`. No valida el rango: eso lo decide `_validar_fecha`.
    """
    hoy = hoy or now_mx().date()
    norm = _normalizar(texto)
    palabras = set(norm.split())
    if "antier" in palabras or "anteayer" in palabras:
        return hoy - timedelta(days=2)
    if "ayer" in palabras:
        return hoy - timedelta(days=1)
    if "hoy" in palabras:
        return hoy
    m = RE_FECHA_ISO.search(str(texto or ""))
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    m = RE_FECHA_NUM.search(str(texto or ""))
    if m:
        dia, mes, anio = int(m.group(1)), int(m.group(2)), m.group(3)
        if anio is None:
            anio = hoy.year
        else:
            anio = int(anio)
            if anio < 100:
                anio += 2000
        try:
            return date(anio, mes, dia)
        except ValueError:
            return None
    return None


def motivo_de(texto):
    """Lo que viene después de «por», sin signos al borde."""
    m = RE_MOTIVO.search(str(texto or ""))
    if not m:
        return ""
    return _texto(m.group(1), MOTIVO_MAX).strip(" .,;:-")


def _validar_fecha(fecha, hoy):
    """`(ok, texto)` con el rango permitido."""
    if fecha > hoy:
        return False, TEXTO_FECHA_FUTURA
    if (hoy - fecha).days > MAX_FECHA_ATRAS:
        return False, TEXTO_FECHA_VIEJA.format(dias=MAX_FECHA_ATRAS)
    return True, ""


def _fecha_texto(fecha):
    return fecha.strftime("%d/%m/%Y") if fecha else "(sin fecha)"


def _tipo_largo(tipo):
    return "retardo" if tipo == TIPO_RETARDO else "falta"


# ─── Estado de la conversación ───────────────────────────────────────────────
def _conexion():
    """Conexión compartida del hilo (NO cerrar). Los tests la doblan."""
    import eccsa_db
    return eccsa_db.get_connection()


def _leer_estado(chat_id, conn=None):
    """Fila más reciente del chat para ESTA acción, si sigue viva."""
    conexion = conn if conn is not None else _conexion()
    try:
        cur = conexion.cursor(as_dict=True)
    except TypeError:
        return None
    with cur:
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
    # La fecha viaja como ISO para que el JSON vuelva a ser una fecha.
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


# ─── Base de datos ───────────────────────────────────────────────────────────

# La solicitud se guarda aparte de `HUB_AsistenciaDiaria`: el cálculo de
# asistencia queda intacto y el administrador decide si lo corrige.
SQL_PENDIENTE = (
    "SELECT TOP 1 Id FROM HUB_AsistenciaJustificaciones "
    "WHERE IdUsuario = %s AND Fecha = %s AND Tipo = %s AND Estado = %s"
)

SQL_INSERT = (
    "INSERT INTO HUB_AsistenciaJustificaciones "
    "(IdUsuario, Fecha, Tipo, Motivo, Estado, Origen) "
    "VALUES (%s, %s, %s, %s, %s, %s)"
)


def _hay_pendiente(conn, id_usuario, fecha, tipo):
    """True si ya hay una solicitud PENDIENTE de ese día y tipo."""
    conexion = conn if conn is not None else _conexion()
    with conexion.cursor() as cur:
        cur.execute(SQL_PENDIENTE, (int(id_usuario), fecha, tipo,
                                    TIPO_PENDIENTE))
        return bool(cur.fetchone())


def _insertar(conn, id_usuario, fecha, tipo, motivo):
    """Inserta la solicitud PENDIENTE y devuelve su Id."""
    conexion = conn if conn is not None else _conexion()
    cur = conexion.cursor()
    try:
        cur.execute(SQL_INSERT, (int(id_usuario), fecha, tipo, motivo,
                                 TIPO_PENDIENTE, ORIGEN))
        cur.execute("SELECT @@IDENTITY")
        fila = cur.fetchone()
        nuevo = int(fila[0]) if fila and fila[0] else None
        conexion.commit()
        return nuevo
    except Exception:
        try:
            conexion.rollback()
        except Exception:
            pass
        raise
    finally:
        try:
            cur.close()
        except Exception:
            pass


# ─── Flujo ───────────────────────────────────────────────────────────────────
def _resumen(datos):
    return "\n".join([
        "Voy a levantar esta justificación:",
        "",
        f"Fecha: {_fecha_texto(datos.get('fecha'))}",
        f"Tipo: {_tipo_largo(datos.get('tipo'))}",
        f"Motivo: {datos.get('motivo') or '(falta)'}",
        "",
        "Queda pendiente de aprobación; no cambia la asistencia registrada. "
        "Responde «sí» para enviarla o «no» para cancelar.",
    ])


def _guardar_estado(estado, usuario, paso, datos, conn):
    try:
        _escribir_estado(estado.get("chat_id"), _id_usuario(usuario), paso,
                         datos, conn, estado_id=estado.get("id"))
    except Exception as exc:
        _log(f"no se pudo guardar el paso {paso}: {exc}")


def _siguiente(datos):
    """`(paso, espera)` según lo que falte, en el orden del flujo."""
    if not datos.get("fecha"):
        return PASO_CAPTURA, "fecha"
    if not datos.get("tipo"):
        return PASO_CAPTURA, "tipo"
    if not datos.get("motivo"):
        return PASO_CAPTURA, "motivo"
    return PASO_CONFIRMAR, None


def _pregunta(espera):
    if espera == "fecha":
        return TEXTO_FECHA
    if espera == "tipo":
        return TEXTO_TIPO
    return TEXTO_MOTIVO


def _avanzar(estado, usuario, datos, conn):
    paso, espera = _siguiente(datos)
    datos["espera"] = espera
    _guardar_estado(estado, usuario, paso, datos, conn)
    if paso == PASO_CONFIRMAR:
        return _resumen(datos)
    return _pregunta(espera)


def _iniciar(datos_mensaje, usuario, texto, conn):
    """Arranca con lo que ya venga dicho en el mensaje."""
    estado = {"id": None, "paso": "", "datos": {},
              "chat_id": datos_mensaje.get("chat_id"),
              "id_usuario": _id_usuario(usuario)}
    datos = {"fecha": fecha_de(texto), "tipo": tipo_de(texto),
             "motivo": motivo_de(texto), "espera": None}
    return _avanzar(estado, usuario, datos, conn)


def _continuar(estado, usuario, texto, norm, conn):
    """Sigue el flujo con lo que acaba de escribir la persona."""
    datos = dict(estado.get("datos") or {})
    paso = estado.get("paso")
    espera = datos.get("espera")
    hoy = now_mx().date()
    if datos.get("fecha") and isinstance(datos.get("fecha"), str):
        try:
            datos["fecha"] = date.fromisoformat(datos["fecha"])
        except ValueError:
            datos["fecha"] = None

    if paso == PASO_CONFIRMAR:
        if _afirmativo(norm):
            return _ejecutar(estado, usuario, datos, conn)
        return _resumen(datos)

    if espera == "fecha":
        fecha = fecha_de(texto, hoy)
        if fecha is None:
            return TEXTO_FECHA_INVALIDA
        ok, aviso = _validar_fecha(fecha, hoy)
        if not ok:
            return aviso
        datos["fecha"] = fecha

    elif espera == "tipo":
        tipo = tipo_de(texto)
        if tipo is None:
            return TEXTO_TIPO_INVALIDO
        datos["tipo"] = tipo

    elif espera == "motivo":
        motivo = _texto(texto, MOTIVO_MAX).strip(" .,;:-")
        if len(motivo) < MOTIVO_MIN:
            return TEXTO_MOTIVO_CORTO
        datos["motivo"] = motivo

    return _avanzar(estado, usuario, datos, conn)


def _ejecutar(estado, usuario, datos, conn):
    """Confirma y guarda. Solo se llega aquí con un «sí»."""
    id_usuario = _id_usuario(usuario)
    fecha = datos.get("fecha")
    if isinstance(fecha, str):
        try:
            fecha = date.fromisoformat(fecha)
        except ValueError:
            fecha = None
    tipo = datos.get("tipo")
    motivo = datos.get("motivo") or ""
    if not fecha or tipo not in (TIPO_RETARDO, TIPO_FALTA) \
            or len(motivo) < MOTIVO_MIN:
        return _cerrar(estado, PASO_ERROR, "incompleta",
                       TEXTO_NO_GUARDE.format(
                           motivo="faltan datos de la solicitud."),
                       datos, conn)

    hoy = now_mx().date()
    ok, aviso = _validar_fecha(fecha, hoy)
    if not ok:
        return _cerrar(estado, PASO_ERROR, "fecha fuera de rango", aviso,
                       datos, conn)

    try:
        if _hay_pendiente(conn, id_usuario, fecha, tipo):
            return _cerrar(estado, PASO_DUPLICADO, "ya hay una pendiente",
                           TEXTO_DUPLICADO.format(
                               fecha=_fecha_texto(fecha),
                               tipo_largo=_tipo_largo(tipo)), datos, conn)
    except Exception as exc:
        _log(f"no se pudo revisar la solicitud pendiente: {exc}")
        # Se sigue: el índice de la migración no es único; vale más registrar
        # la solicitud que perderla por no poder leer una fila.

    try:
        nuevo = _insertar(conn, id_usuario, fecha, tipo, motivo)
    except Exception as exc:
        _log(f"no se pudo insertar la justificación: {exc}")
        return _cerrar(estado, PASO_ERROR, "error al guardar",
                       TEXTO_NO_GUARDE.format(
                           motivo="hubo un error al guardar."), datos, conn)

    datos["id_justificacion"] = nuevo
    texto = (f"Justificación registrada para el {_fecha_texto(fecha)} "
             f"({_tipo_largo(tipo)}). Queda pendiente de aprobación; "
             "la asistencia registrada no se modifica.")
    if nuevo:
        texto += f" Folio: {int(nuevo)}."
    return _cerrar(estado, PASO_HECHO,
                   f"justificación {nuevo} ({tipo})", texto, datos, conn)


# ─── Consultas públicas de la acción ─────────────────────────────────────────
def en_curso(chat_id, conn=None):
    """True si el chat tiene una justificación a medias."""
    if conn is None:
        try:
            import config_db
            if not str((config_db.load_db_config() or {}).get(
                    "password") or "").strip():
                return False
        except Exception:
            return False
    try:
        return bool(_leer_estado(chat_id, conn))
    except Exception:
        return False


def cancelar(chat_id, conn=None):
    """
    Cierra la acción en curso sin escribir la solicitud.

    Devuelve True si había una acción que cerrar.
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


# ─── Entrada ─────────────────────────────────────────────────────────────────
def atender(datos, persona=None, conn=None):
    """
    Devuelve la respuesta de la justificación, o None si no hay nada.

    `persona` es la fila de `HUB_UsuariosWhatsapp`/`HUB_Users` ya resuelta.
    Si se omite, se resuelve por el teléfono. Un desconocido devuelve None
    siempre: solo se escribe a nombre de alguien registrado.
    """
    datos = datos or {}
    chat_id = str(datos.get("chat_id") or "").strip()
    if not chat_id:
        return None

    usuario = persona if persona is not None else _resolver_persona(
        datos.get("telefono"))
    if not _id_usuario(usuario):
        return None

    if str(chat_id).endswith("@g.us"):
        return None

    if not _whatsapp_activo():
        return None

    texto = _texto(datos.get("texto"))
    norm = _normalizar(texto)

    try:
        estado = _leer_estado(chat_id, conn)

        if estado and _es_cancelar(norm):
            return _cerrar(estado, PASO_CANCELADO, "cancelado por la persona",
                           TEXTO_CANCELADO, estado.get("datos") or {}, conn)

        if estado:
            return _continuar(estado, usuario, texto, norm, conn)

        if pide(texto):
            return _iniciar({"chat_id": chat_id}, usuario, texto, conn)
    except Exception as exc:
        _log(f"la justificación falló y se ignora: {exc}")
        return None

    return None

