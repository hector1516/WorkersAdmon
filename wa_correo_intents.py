"""
wa_correo_intents.py — reglas temporales de aviso de correo por WhatsApp
=======================================================================

El usuario pide que le avisen cuando llegue un correo de alguien. Eso no es una
busqueda: es una regla de `HUB_MailboxReglas` con `Accion = 'NOTIFICAR_WA'`, la
misma tabla que filtra el worker de Mailbox. La regla es **por usuario**, no por
cuenta: se aplica a todos los buzones que tenga asignados en
`HUB_MailboxCuentasLinks`.

Frases que atiende:

    «notifícame el próximo correo de sales@hunsn.com»
    «avísame cuando llegue un correo de sales@hunsn.com»
    «notifícame los correos de sales@hunsn.com por 7 días»
    «mis reglas de correo»
    «cancela la regla de sales@hunsn.com»

Por omision la regla es **solo el proximo correo**: `LimiteEjecuciones = 1`,
`Expira = NULL`, `AdjuntosPdf = 1`, `ResumenIa = 1`. Si el usuario dice «todos»,
«siempre», «cada correo» o «por N dias», la regla es recurrente:
`LimiteEjecuciones = NULL` y `Expira = ahora + N dias` (7 si no dice cuantos).

Reglas de seguridad:

- Solo direcciones o dominios validos. Si no hay ninguno, se pide.
- La confirmacion es explicita: se muestra el resumen y solo se crea con «si».
- No se crea si el usuario no tiene al menos un buzon asignado.
- No se duplica una regla activa igual (mismo campo y valor).
- Listar y cancelar solo tocan reglas del propio usuario.
- El estado del flujo vive en `HUB_BotAcciones` con `Accion = 'regla_correo'`.

Contrato:

    atender(datos, persona=None, conn=None) -> str | None
    pide(texto) -> bool
    en_curso(chat_id, conn=None) -> bool
    cancelar(chat_id, conn=None) -> bool
    objetivo_de(texto) -> (campo, valor, etiqueta)
    recurrencia_de(texto) -> (recurrente, dias)

    python -m py_compile wa_correo_intents.py
    python -m unittest tests.test_wa_correo_intents -v
"""
import json
import re
import unicodedata
from datetime import timedelta

from tz_mx import now_mx

ACCION = "regla_correo"
ACCION_REGLA = "NOTIFICAR_WA"

PASO_CAPTURA = "captura"
PASO_CONFIRMAR = "confirmar"
PASO_HECHO = "hecho"
PASO_CANCELADO = "cancelado"
PASO_ERROR = "error"

FINALES = frozenset({PASO_HECHO, PASO_CANCELADO, PASO_ERROR})

VIGENCIA_MINUTOS = 30
DIAS_DEFECTO = 7
DIAS_MAX = 365
MAX_TEXTO = 800
PRIORIDAD = 100

AFIRMATIVOS = frozenset({
    "si", "sí", "confirmo", "confirmar", "correcto", "va", "ok", "okay",
    "dale", "adelante", "creala", "créala",
})
NEGATIVOS = frozenset({
    "no", "cancelar", "cancela", "cancelalo", "nel", "mejor no",
    "no gracias", "no, gracias",
})

PALABRAS_AVISO = ("notificame", "avísame", "avisame", "notificar", "avisar",
                  "notifico", "aviso")
PALABRAS_RECURRENTE = (
    "todos los correos", "todos", "siempre", "cada correo", "cada vez",
    "en adelante", "siempre que llegue",
)

RE_CORREO = re.compile(
    r"\b([a-z0-9._%+\-]+@[a-z0-9](?:[a-z0-9\-]*[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9\-]*[a-z0-9])?)+)\b", re.I)
RE_DOMINIO = re.compile(
    r"\b([a-z0-9](?:[a-z0-9\-]*[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9\-]*[a-z0-9])?)+)\b", re.I)
RE_DIAS = re.compile(r"\b(?:por|durante)\s+(\d{1,3})\s*dias?\b", re.I)

TEXTO_CORREO = ("¿De qué correo quieres que te avise? Escríbelo completo, "
                "por ejemplo sales@hunsn.com.")
TEXTO_CORREO_INVALIDO = ("Ese correo no se ve válido. Escríbelo completo, por "
                         "ejemplo sales@hunsn.com o hunsn.com.")
TEXTO_SIN_CUENTAS = ("No tienes ninguna cuenta de Mailbox asignada, así que no "
                     "puedo avisarte de ese correo. Pídele a un administrador "
                     "que te asigne una cuenta.")
TEXTO_CANCELADO = "Cancelé la regla de correo. No se creó nada."
TEXTO_CANCELA_CORREO = ("Dime de qué correo es la regla que quieres cancelar, "
                        "por ejemplo «cancela la regla de sales@hunsn.com».")
TEXTO_NO_GUARDE = "No pude crear la regla: {motivo} No se registró nada."


def _log(mensaje):
    print(f"[wa_correo_intents] {mensaje}", flush=True)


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
    if not isinstance(persona, dict):
        return None
    try:
        valor = int(persona.get("id"))
    except (TypeError, ValueError):
        return None
    return valor if valor > 0 else None


def _resolver_persona(telefono):
    try:
        import wa_bot
        return wa_bot.identificar(telefono)
    except Exception as exc:
        _log(f"no se pudo resolver el teléfono: {exc}")
        return None


def _afirmativo(norm):
    return bool(norm) and (norm in AFIRMATIVOS or norm.startswith("si ")
                           or norm.startswith("confirmo"))


def _es_cancelar(norm):
    return norm in NEGATIVOS or norm.startswith("cancel")


# ─── Correo, dominio y recurrencia ───────────────────────────────────────────

def _dominio_valido(dominio):
    """Etiquetas DNS razonables y un TLD alfabético de 2+ letras."""
    dominio = str(dominio or "").strip().lower().strip(".")
    if not dominio or len(dominio) > 253 or " " in dominio or ".." in dominio:
        return ""
    etiquetas = dominio.split(".")
    if len(etiquetas) < 2:
        return ""
    for etiqueta in etiquetas:
        if not etiqueta or len(etiqueta) > 63:
            return ""
        if etiqueta[0] == "-" or etiqueta[-1] == "-":
            return ""
        if not re.match(r"^[a-z0-9\-]+$", etiqueta):
            return ""
    if not re.match(r"^[a-z]{2,}$", etiquetas[-1]):
        return ""
    return dominio


def _normalizar_correo(valor):
    """Correo canónico en minúsculas, o "" si no es válido."""
    correo = str(valor or "").strip().lower()
    if len(correo) > 254 or correo.count("@") != 1:
        return ""
    local, dominio = correo.split("@")
    if not local or len(local) > 64:
        return ""
    if local[0] == "." or local[-1] == "." or ".." in local:
        return ""
    if not re.match(r"^[a-z0-9!#$%&'*+/=?^_`{|}~.\-]+$", local):
        return ""
    dominio = _dominio_valido(dominio)
    return f"{local}@{dominio}" if dominio else ""


def correo_de(texto):
    """Primer correo válido del mensaje, o ""."""
    for m in RE_CORREO.finditer(str(texto or "")):
        correo = _normalizar_correo(m.group(1))
        if correo:
            return correo
    return ""


def dominio_de(texto):
    """Primer dominio válido que no venga dentro de un correo, o ""."""
    limpio = RE_CORREO.sub(" ", str(texto or ""))
    for m in RE_DOMINIO.finditer(limpio):
        dominio = _dominio_valido(m.group(1))
        if dominio:
            return dominio
    return ""


def objetivo_de(texto):
    """
    `(campo, valor, etiqueta)` del correo o dominio pedido.

    Un correo se filtra por `FROM = correo`; un dominio suelto, por
    `DOMINIO = dominio`. Sin objetivo, `("", "", "")`.
    """
    correo = correo_de(texto)
    if correo:
        return "FROM", correo, correo
    dominio = dominio_de(texto)
    if dominio:
        return "DOMINIO", dominio, dominio
    return "", "", ""


def recurrencia_de(texto):
    """
    `(recurrente, dias)`.

    «por 7 días» manda; si solo dice «todos», «siempre» o «cada correo», son
    `DIAS_DEFECTO` días. Sin ninguna de esas frases, solo el próximo correo.
    """
    norm = _normalizar(texto)
    m = RE_DIAS.search(norm)
    if m:
        return True, max(1, min(int(m.group(1)), DIAS_MAX))
    if any(frase in norm for frase in PALABRAS_RECURRENTE):
        return True, DIAS_DEFECTO
    return False, 0


def _pide_aviso(texto):
    norm = _normalizar(texto)
    if not norm:
        return False
    if "reglas de correo" in norm or "regla de correo" in norm:
        return True
    if "cancela la regla" in norm or "cancelar la regla" in norm:
        return True
    if "cancela la regla de correo" in norm:
        return True
    return (any(p in norm for p in PALABRAS_AVISO)
            and ("correo" in norm or "correos" in norm or "mail" in norm))


def _pide_listar(texto):
    norm = _normalizar(texto)
    return ("mis reglas de correo" in norm
            or "reglas de correo" in norm
            or "mis reglas" in norm and "correo" in norm)


def _pide_cancelar_regla(texto):
    norm = _normalizar(texto)
    return ("cancela la regla" in norm or "cancelar la regla" in norm)


def pide(texto):
    """True si el mensaje habla de reglas de aviso de correo."""
    return _pide_aviso(texto)


# ─── Textos ──────────────────────────────────────────────────────────────────

def _fecha_texto(valor):
    if not valor:
        return ""
    if hasattr(valor, "strftime"):
        return valor.strftime("%d/%m/%Y")
    return str(valor)[:10]


def _resumen(datos):
    es_correo = (datos.get("campo") or "").upper() == "FROM"
    etiqueta = "Correo" if es_correo else "Dominio"
    cuentas = datos.get("cuentas") or []
    recurrente = bool(datos.get("recurrente"))
    dias = int(datos.get("dias") or 0)
    lineas = [
        "Voy a crear esta regla de correo:",
        "",
        f"{etiqueta}: {datos.get('valor') or ''}",
        "Cuentas: " + (", ".join(cuentas) if cuentas else "(sin cuentas)"),
    ]
    if recurrente:
        lineas.append(f"Aviso: cada correo durante {dias} días")
        lineas.append("Límite: sin límite de ejecuciones")
    else:
        lineas.append("Aviso: solo el próximo correo")
        lineas.append("Límite: 1 ejecución")
    lineas += [
        "Formato: resumen con IA y adjuntos en PDF.",
        "",
        "Responde «sí» para crearla o «no» para cancelar.",
    ]
    return "\n".join(lineas)


def _resumen_regla(regla, cuentas_texto):
    campo = (regla.get("Campo") or "").upper()
    valor = regla.get("Valor") or ""
    etiqueta = "Correo" if campo == "FROM" else "Dominio"
    limite = regla.get("LimiteEjecuciones")
    expira = _fecha_texto(regla.get("Expira"))
    if limite == 1 and not expira:
        aviso = "solo el próximo correo"
    elif expira:
        aviso = f"cada correo hasta {expira}"
    else:
        aviso = "sin límite"
    partes = [f"{etiqueta}: {valor}", f"Cuentas: {cuentas_texto}",
              f"Aviso: {aviso}"]
    veces = regla.get("VecesEjecutada")
    if veces:
        partes.append(f"Ejecutada: {int(veces)} vez/veces")
    return " · ".join(partes)


# ─── Base de datos ───────────────────────────────────────────────────────────

SQL_CUENTAS = """
    SELECT c.Id, c.Alias, c.Email
    FROM HUB_MailboxCuentasLinks l
    INNER JOIN HUB_MailboxCuentas c ON c.Id = l.IdCuenta
    WHERE l.IdUsuario = %s
    ORDER BY c.Id
"""

SQL_REGLA_ACTIVA = """
    SELECT TOP 1 Id
    FROM HUB_MailboxReglas
    WHERE IdUsuario = %s AND Activa = 1 AND Accion = %s
      AND Campo = %s AND Operador = 'IGUAL' AND Valor = %s
    ORDER BY Id DESC
"""

SQL_REGLA_INSERT = """
    INSERT INTO HUB_MailboxReglas
        (IdUsuario, Prioridad, Campo, Operador, Valor, Accion, Etiqueta,
         Activa, LimiteEjecuciones, Expira, AdjuntosPdf, ResumenIa)
    VALUES (%s, %s, %s, %s, %s, %s, NULL, 1, %s, %s, 1, 1)
"""

SQL_REGLAS_ACTIVAS = """
    SELECT Id, Campo, Operador, Valor, LimiteEjecuciones, Expira,
           VecesEjecutada, Creado
    FROM HUB_MailboxReglas
    WHERE IdUsuario = %s AND Activa = 1 AND Accion = %s
    ORDER BY Id DESC
"""

SQL_APAGAR = """
    UPDATE HUB_MailboxReglas SET Activa = 0
    WHERE IdUsuario = %s AND Activa = 1 AND Accion = %s
      AND Operador = 'IGUAL'
      AND ((Campo = 'FROM' AND Valor = %s)
           OR (Campo = 'DOMINIO' AND Valor = %s))
"""


def _conexion():
    """Conexión compartida del hilo (NO cerrar). Los tests la doblan."""
    import eccsa_db
    return eccsa_db.get_connection()


def _filas(conn, sql, params):
    cur = conn.cursor()
    try:
        cur.execute(sql, params)
        return cur.fetchall() or []
    finally:
        try:
            cur.close()
        except Exception:
            pass


def _cuentas(id_usuario, conn):
    """Buzones asignados al usuario: `[{id, nombre}]`."""
    conexion = conn if conn is not None else _conexion()
    filas = _filas(conexion, SQL_CUENTAS, (int(id_usuario),))
    cuentas = []
    for fila in filas:
        if isinstance(fila, dict):
            nombre = (fila.get("Alias") or fila.get("Email") or "").strip()
            ident = fila.get("Id")
        else:
            ident = fila[0]
            nombre = str(fila[1] or fila[2] or "").strip()
        if nombre:
            cuentas.append({"id": ident, "nombre": nombre})
    return cuentas


def _regla_activa(id_usuario, campo, valor, conn):
    """True si ya hay una regla activa igual para ese usuario."""
    conexion = conn if conn is not None else _conexion()
    return bool(_filas(conexion, SQL_REGLA_ACTIVA,
                       (int(id_usuario), ACCION_REGLA, campo, valor)))


def _insertar_regla(id_usuario, campo, valor, limite, expira, conn):
    """Inserta la regla y devuelve su Id."""
    conexion = conn if conn is not None else _conexion()
    cur = conexion.cursor()
    try:
        cur.execute(SQL_REGLA_INSERT,
                    (int(id_usuario), PRIORIDAD, campo, "IGUAL", valor,
                     ACCION_REGLA, limite, expira))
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


def _reglas_activas(id_usuario, conn):
    """Reglas NOTIFICAR_WA activas del usuario, como diccionarios."""
    conexion = conn if conn is not None else _conexion()
    filas = _filas(conexion, SQL_REGLAS_ACTIVAS,
                   (int(id_usuario), ACCION_REGLA))
    reglas = []
    for fila in filas:
        if isinstance(fila, dict):
            reglas.append(dict(fila))
            continue
        reglas.append({
            "Id": fila[0], "Campo": fila[1], "Operador": fila[2],
            "Valor": fila[3], "LimiteEjecuciones": fila[4],
            "Expira": fila[5], "VecesEjecutada": fila[6], "Creado": fila[7],
        })
    return reglas


def _apagar_regla(id_usuario, campo, valor, conn):
    """Apaga la regla del correo indicado. Devuelve cuántas filas cambió."""
    conexion = conn if conn is not None else _conexion()
    cur = conexion.cursor()
    try:
        cur.execute(SQL_APAGAR,
                    (int(id_usuario), ACCION_REGLA, campo, valor))
        cambiadas = int(cur.rowcount or 0)
        conexion.commit()
        return cambiadas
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


# ─── Estado de la conversación ───────────────────────────────────────────────

def _leer_estado(chat_id, conn=None):
    conexion = conn if conn is not None else _conexion()
    try:
        cur = conexion.cursor(as_dict=True)
    except TypeError:
        return None
    with cur:
        cur.execute(
            "SELECT TOP 1 Id, ChatId, IdUsuario, Paso, Datos "
            "FROM HUB_BotAcciones WHERE ChatId = %s AND Accion = %s "
            f"AND Actualizado >= DATEADD(MINUTE, -{int(VIGENCIA_MINUTOS)}, GETDATE()) "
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
    datos = dict(datos or {})
    datos["resultado"] = resultado
    datos["cerrado"] = now_mx().strftime("%Y-%m-%d %H:%M")
    try:
        _escribir_estado(estado.get("chat_id"), estado.get("id_usuario"),
                         paso, datos, conn, estado_id=estado.get("id"))
    except Exception as exc:
        _log(f"no se pudo cerrar la acción: {exc}")
    return texto


def _guardar(estado, usuario, paso, datos, conn):
    try:
        _escribir_estado(estado.get("chat_id"), _id_usuario(usuario), paso,
                         datos, conn, estado_id=estado.get("id"))
    except Exception as exc:
        _log(f"no se pudo guardar el paso {paso}: {exc}")


# ─── Flujo ───────────────────────────────────────────────────────────────────

def _avanzar(estado, usuario, datos, conn):
    """
    Guarda el objetivo y, si ya hay cuentas, pide confirmación.

    Sin objetivo se queda preguntando el correo; sin cuentas, explica y cierra.
    """
    campo, valor, etiqueta = objetivo_de(datos.get("texto_objetivo") or "")
    if valor:
        datos["campo"] = campo
        datos["valor"] = valor
        datos["etiqueta"] = etiqueta
    if not datos.get("valor"):
        datos["espera"] = "correo"
        _guardar(estado, usuario, PASO_CAPTURA, datos, conn)
        return TEXTO_CORREO_INVALIDO

    cuentas = _cuentas(_id_usuario(usuario), conn)
    if not cuentas:
        return _cerrar(estado, PASO_ERROR, "sin cuentas", TEXTO_SIN_CUENTAS,
                       datos, conn)
    datos["cuentas"] = [c["nombre"] for c in cuentas]
    datos["espera"] = None
    _guardar(estado, usuario, PASO_CONFIRMAR, datos, conn)
    return _resumen(datos)


def _iniciar(datos_mensaje, usuario, texto, conn):
    recurrente, dias = recurrencia_de(texto)
    campo, valor, etiqueta = objetivo_de(texto)
    estado = {"id": None, "paso": "", "datos": {},
              "chat_id": datos_mensaje.get("chat_id"),
              "id_usuario": _id_usuario(usuario)}
    datos = {"campo": campo, "valor": valor, "etiqueta": etiqueta,
             "recurrente": recurrente, "dias": dias,
             "texto_objetivo": texto, "espera": None}
    if not valor:
        datos["espera"] = "correo"
        _guardar(estado, usuario, PASO_CAPTURA, datos, conn)
        return TEXTO_CORREO
    return _avanzar(estado, usuario, datos, conn)


def _continuar(estado, usuario, texto, norm, conn):
    datos = dict(estado.get("datos") or {})
    if estado.get("paso") == PASO_CONFIRMAR:
        if _afirmativo(norm):
            return _ejecutar(estado, usuario, datos, conn)
        return _resumen(datos)

    if datos.get("espera") == "correo":
        campo, valor, etiqueta = objetivo_de(texto)
        if not valor:
            return TEXTO_CORREO_INVALIDO
        datos["texto_objetivo"] = texto
        datos["campo"] = campo
        datos["valor"] = valor
        datos["etiqueta"] = etiqueta
    return _avanzar(estado, usuario, datos, conn)


def _ejecutar(estado, usuario, datos, conn):
    """Crea la regla. Solo se llega aquí con un «sí»."""
    id_usuario = _id_usuario(usuario)
    campo = (datos.get("campo") or "").upper()
    valor = datos.get("valor") or ""
    if not id_usuario or not campo or not valor:
        return _cerrar(estado, PASO_ERROR, "incompleta",
                       TEXTO_NO_GUARDE.format(motivo="faltan datos."),
                       datos, conn)

    try:
        cuentas = _cuentas(id_usuario, conn)
    except Exception as exc:
        _log(f"no se pudieron leer las cuentas: {exc}")
        cuentas = []
    if not cuentas:
        return _cerrar(estado, PASO_ERROR, "sin cuentas", TEXTO_SIN_CUENTAS,
                       datos, conn)

    try:
        if _regla_activa(id_usuario, campo, valor, conn):
            return _cerrar(
                estado, PASO_HECHO, "ya existía",
                f"Ya tenías una regla activa para {valor}. No creé otra.",
                datos, conn)
    except Exception as exc:
        _log(f"no se pudo revisar la regla existente: {exc}")

    recurrente = bool(datos.get("recurrente"))
    dias = int(datos.get("dias") or DIAS_DEFECTO)
    limite = None if recurrente else 1
    expira = (now_mx() + timedelta(days=dias)) if recurrente else None

    try:
        nuevo = _insertar_regla(id_usuario, campo, valor, limite, expira, conn)
    except Exception as exc:
        _log(f"no se pudo insertar la regla: {exc}")
        return _cerrar(estado, PASO_ERROR, "error al guardar",
                       TEXTO_NO_GUARDE.format(
                           motivo="hubo un error al guardar."), datos, conn)

    datos["id_regla"] = nuevo
    if recurrente:
        texto = (f"Regla creada para {valor}: te aviso de cada correo hasta el "
                 f"{_fecha_texto(expira)}. Aplica a: "
                 f"{', '.join(c['nombre'] for c in cuentas)}.")
    else:
        texto = (f"Regla creada para {valor}: te aviso del próximo correo. "
                 f"Aplica a: {', '.join(c['nombre'] for c in cuentas)}.")
    return _cerrar(estado, PASO_HECHO,
                   f"regla {nuevo} ({campo} {valor})", texto, datos, conn)


def _listar(usuario, conn):
    id_usuario = _id_usuario(usuario)
    try:
        cuentas = _cuentas(id_usuario, conn)
    except Exception as exc:
        _log(f"no se pudieron leer las cuentas: {exc}")
        cuentas = []
    cuentas_texto = (", ".join(c["nombre"] for c in cuentas)
                     if cuentas else "(sin cuentas asignadas)")
    try:
        reglas = _reglas_activas(id_usuario, conn)
    except Exception as exc:
        _log(f"no se pudieron leer las reglas: {exc}")
        return "No pude consultar tus reglas de correo en este momento."
    if not reglas:
        return ("No tienes reglas de correo activas. Puedes pedir una con "
                "«notifícame el próximo correo de sales@hunsn.com».")
    lineas = ["Tus reglas de correo activas:"]
    for i, regla in enumerate(reglas[:10], 1):
        lineas.append(f"{i}. {_resumen_regla(regla, cuentas_texto)}")
    if len(reglas) > 10:
        lineas.append(f"y {len(reglas) - 10} más")
    return "\n".join(lineas)


def _cancelar_regla(usuario, texto, conn):
    campo, valor, _etiqueta = objetivo_de(texto)
    if not valor:
        return TEXTO_CANCELA_CORREO
    try:
        cambiadas = _apagar_regla(_id_usuario(usuario), campo, valor, conn)
    except Exception as exc:
        _log(f"no se pudo apagar la regla: {exc}")
        return "No pude cancelar la regla en este momento; intenta más tarde."
    if cambiadas:
        return f"Listo, apagué la regla de {valor}. Ya no te avisaré de ese correo."
    return f"No encontré una regla activa de {valor} a tu nombre."


# ─── Consultas públicas de la acción ─────────────────────────────────────────

def en_curso(chat_id, conn=None):
    """True si el chat tiene una regla de correo a medias."""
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
    """Cierra la regla en curso sin crear nada. True si había una."""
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
    Devuelve la respuesta de la regla de correo, o None si no hay nada.

    `persona` es el usuario ya resuelto; si se omite, se resuelve por teléfono.
    Un desconocido o un grupo devuelven None: las reglas son por usuario.
    """
    datos = datos or {}
    chat_id = str(datos.get("chat_id") or "").strip()
    if not chat_id or chat_id.endswith("@g.us"):
        return None

    usuario = persona if persona is not None else _resolver_persona(
        datos.get("telefono"))
    if not _id_usuario(usuario):
        return None

    texto = _texto(datos.get("texto"))
    norm = _normalizar(texto)
    if not norm:
        return None

    try:
        estado = _leer_estado(chat_id, conn)

        if estado:
            # «cancela la regla de X» es otra orden: cierra el flujo actual y
            # sigue con la cancelación pedida, sin crear nada.
            if _pide_cancelar_regla(norm):
                _cerrar(estado, PASO_CANCELADO, "interrumpido por otra orden",
                        "", estado.get("datos") or {}, conn)
                estado = None
            elif _es_cancelar(norm):
                return _cerrar(estado, PASO_CANCELADO, "cancelado por la persona",
                               TEXTO_CANCELADO, estado.get("datos") or {}, conn)
            else:
                return _continuar(estado, usuario, texto, norm, conn)

        if _pide_cancelar_regla(norm):
            return _cancelar_regla(usuario, texto, conn)
        if _pide_listar(norm):
            return _listar(usuario, conn)
        if pide(texto):
            return _iniciar(datos, usuario, texto, conn)
    except Exception as exc:
        _log(f"la regla de correo falló y se ignora: {exc}")
        return None

    return None
