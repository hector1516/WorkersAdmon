"""
mailbox_worker/filtros.py — reglas de filtrado y respuestas automáticas.

Corre al final del sync de cada cuenta, sobre los mensajes **nuevos** de ese
ciclo (nunca sobre el backlog: ver `aplicar_reglas_de_cuenta`).

─── LA REGLA DE ORO DE ESTE MÓDULO ────────────────────────────────────────────

**Las reglas se aplican por la primera que matchea, y en orden de prioridad.**
No hay O ni negación, a propósito: un motor de reglas con O y negación es un
motor que nadie entiende después de seis meses, y el usuario que no entiende sus
reglas las desactiva. El esquema (`HUB_MailboxReglas`) lo refleja: un `Campo`,
un `Operador`, un `Valor`, una `Accion`.

**Una regla `ARCHIVAR` mueve el mensaje y se detiene.** No sigue evaluando: si
el mensaje ya está en Archivados, la siguiente regla "mover a Spam" lo sacaría
de ahí. Solo `ETIQUETAR` continúa, porque etiquetar no mueve el mensaje.

─── AUTO-RESPUESTAS: LAS TRES GUARDAS ─────────────────────────────────────────

Un auto-responder sin guardas es un arma: contesta al jefe, contesta a sí mismo
por el hilo, y genera 200 correos en cadena. Las tres guardas son:

1. **Nunca a uno mismo**, ni a un correo del mismo dominio corporativo.
2. **Nunca en bucle**: si ya se respondió a ese `Message-ID`, no se vuelve a
   responder. Es la única defensa real contra una cadena de bots que se
   contestan entre ellos.
3. **Nunca a un dominio exento**, ni dentro del horario de oficina si el usuario
   pidió que no.

El auto-responder se ENCOLA, no se manda al instante: pasa por la misma cola y
los mismos reintentos que un correo del usuario.
"""

import re


from .db import ejecuta, filas, una

# Tope del texto que se evalúa con REGEX.
#
# Python `re` no tiene timeout (tampoco en 3.13/3.14). Un patrón con backtracking
# catastrófico sobre un cuerpo de 200 KB congelaría ESTE proceso, y con él TODAS
# las cuentas, porque viven en el mismo worker. Acotando el patrón a 200
# caracteres y el texto a 4000 desaparecen los casos patológicos conocidos. Es
# una mitigación, no una garantía: no hay forma de poner timeout a `re` sin
# moverlo a un hilo.
_MAX_REGEX_PATRON = 200
_MAX_REGEX_TEXTO = 4000

# Dominios de ECCSA: nunca se auto-responden.
_DOMINIOS_PROPIOS = {"ecc-sa.com.mx", "ecc-ssa.com.mx"}

# Columnas del mensaje que las reglas necesitan. Se declara una vez y se usa en
# todos los SELECT para que un cambio de esquema se note en un solo lugar.
_COLS = ("Id, IdCuenta, UID, Carpeta, RemitenteNombre, RemitenteEmail, ParaTexto, "
         "CcTexto, Asunto, Extracto, MessageId, Etiqueta, Visto, Eliminado")


class FiltroError(Exception):
    pass


# ═══════════════════════════════════════════════════════════════════════════════
# Coincidencia
# ═══════════════════════════════════════════════════════════════════════════════

def _valor_de_campo(mensaje: dict, campo: str) -> str:
    """
    El texto contra el que se compara, según el campo de la regla.

    `BODY` usa `Extracto`, no el cuerpo de disco: las reglas corren dentro del
    sync, y leer el cuerpo de cada mensaje nuevo convertiría un ciclo barato en
    miles de lecturas de archivo. Un filtro por palabras del CUERPO con un
    extracto de 480 caracteres es menos potente, y es la decisión correcta.
    """
    campo = (campo or "").upper()
    if campo == "FROM":
        return f"{mensaje.get('RemitenteNombre') or ''} {mensaje.get('RemitenteEmail') or ''}"
    if campo == "TO":
        return f"{mensaje.get('ParaTexto') or ''} {mensaje.get('CcTexto') or ''}"
    if campo == "SUBJECT":
        return mensaje.get("Asunto") or ""
    if campo == "DOMINIO":
        return (mensaje.get("RemitenteEmail") or "").split("@")[-1]
    if campo == "BODY":
        return mensaje.get("Extracto") or ""
    return ""


def _parece_correo(valor: str) -> bool:
    """True si el patrón es un correo suelto, sin nombre ni ``<...>``."""
    return ("@" in valor and " " not in valor
            and "<" not in valor and ">" not in valor)


def coincide(mensaje: dict, regla: dict) -> bool:
    """
    ¿La regla matchea este mensaje?

    Todo se compara en minúsculas salvo con REGEX, donde el usuario controla las
    banderas con `(?i)`. La razón: un usuario escribe "Juan" y espera que
    matchee "JUAN PÉREZ".
    """
    texto = _valor_de_campo(mensaje, regla.get("Campo"))
    patron = (regla.get("Valor") or "").strip()
    if not patron:
        return False
    operador = (regla.get("Operador") or "CONTIENE").upper()

    if operador == "REGEX":
        if len(patron) > _MAX_REGEX_Patron:
            print(f"[filtros] regla {regla.get('Id')}: patrón de {len(patron)} caracteres, "
                  f"no se ejecuta (tope {_MAX_REGEX_PATRON})")
            return False
        try:
            rx = re.compile(patron, re.I)
        except re.error as exc:
            print(f"[filtros] regla {regla.get('Id')}: regex inválida, se ignora ({exc})")
            return False
        return bool(rx.search((texto or "")[:_MAX_REGEX_TEXTO]))

    hay_texto = (texto or "").lower().strip()
    hay_patron = patron.lower()
    if operador == "CONTIENE":
        return hay_patron in hay_texto
    if operador == "IGUAL":
        # FROM se compara contra "Nombre correo", así que un IGUAL con
        # "sales@hunsn.com" nunca coincidía. Si el patrón es un correo suelto,
        # la igualdad se hace contra RemitenteEmail; el nombre no participa.
        if (regla.get("Campo") or "").upper() == "FROM" and _parece_correo(patron):
            correo = (mensaje.get("RemitenteEmail") or "").strip().lower()
            return correo == hay_patron
        return hay_texto == hay_patron
    if operador == "EMPIEZA":
        return hay_texto.startswith(hay_patron)
    if operador == "TERMINA":
        return hay_texto.endswith(hay_patron)
    return False


# ═══════════════════════════════════════════════════════════════════════════════
# Acciones
# ═══════════════════════════════════════════════════════════════════════════════

def _carpeta_por_nombre(cliente, candidatos) -> str:
    """
    La primera carpeta que exista de entre los candidatos.

    Los nombres varían por proveedor e idioma. Si ninguna existe se devuelve el
    primero y el error queda visible en la cola de operaciones: inventar un
    nombre nuevo crearía una carpeta fantasma que el usuario no ve en su cliente
    de correo, y el mensaje "desaparecería" de esta app sin explicación.
    """
    try:
        existentes = {n.lower(): n for n, _f in cliente.list_folders()}
    except Exception:
        existentes = {}
    for nombre in candidatos:
        if nombre in existentes:
            return existentes[nombre]
    return candidatos[0]


def _abrir_sesion_cuenta(cuenta: dict):
    """Abre una sesión IMAP a una cuenta dada (para mover entre cuentas)."""
    from .sync import _abrir
    return _abrir(cuenta, probar=False)


def aplicar_accion(cliente, cuenta, mensaje: dict, regla: dict, destino: str,
                   destino_spam: str = "") -> bool:
    """
    Ejecuta la acción de la regla. Devuelve True si se aplicó.

    Cada acción aísla su excepción: una regla mal formada no puede tumbar el
    sync de la cuenta ni impedir las reglas siguientes del mismo mensaje.

    Si la regla trae `IdCuentaDestino` y `CarpetaDestino`, el movimiento se hace
    contra esa cuenta de destino (abriendo su propia sesión IMAP) en vez de la
    cuenta origen. Esto permite reglas entre cuentas del mismo usuario.
    """
    accion = (regla.get("Accion") or "").upper()
    uid, carpeta, mid = mensaje.get("UID"), mensaje.get("Carpeta"), mensaje.get("Id")
    cid = cuenta["Id"]

    # ¿Regla entre cuentas?
    id_cuenta_destino = regla.get("IdCuentaDestino")
    carpeta_destino_regla = regla.get("CarpetaDestino")

    try:
        if accion == "NO_HACER":
            # Existe para dejar la regla documentada sin aplicarla (borrador).
            return False

        if accion == "NOTIFICAR_WA":
            # Solo se encola. El envío lo hace el proceso de WhatsApp, nunca el
            # sync: un sync que habla con OpenWA ataría la sincronización de
            # correo a la disponibilidad del gateway.
            return _encolar_aviso_wa(mensaje, regla)

        if accion == "MARCAR_LEIDO":
            cliente.select_folder(carpeta)
            cliente.set_flag(uid, "\\Seen", True)
            ejecuta("UPDATE HUB_MailboxMensajes SET Visto = 1 WHERE Id = %s", (mid,))
            return True

        if accion in ("ARCHIVAR", "ELIMINAR", "SPAM"):
            # Resolver carpeta de destino
            if carpeta_destino_regla:
                # Regla entre cuentas: abrir sesión a la cuenta destino
                cuenta_dest = una(
                    "SELECT Id, Alias, Email, ServidorIMAP, PuertoIMAP, "
                    "TipoAuth, CredencialCifrada, CarpetaRaiz "
                    "FROM HUB_MailboxCuentas WHERE Id = %s AND Estado = 'ACTIVA'",
                    (id_cuenta_destino,),
                )
                if not cuenta_dest:
                    print(f"[filtros] regla {regla.get('Id')}: cuenta destino {id_cuenta_destino} no encontrada o inactiva")
                    return False
                cliente_dest = _abrir_sesion_cuenta(cuenta_dest)
                try:
                    carpeta_final = _carpeta_por_nombre(cliente_dest, (carpeta_destino_regla,))
                    cliente_dest.select_folder(carpeta_final)
                    cliente_dest.move_message(uid, carpeta_final)
                finally:
                    try:
                        cliente_dest.close()
                    except Exception:
                        pass
                # Actualizar la base: el mensaje ahora vive en la cuenta destino
                try:
                    if accion == "ELIMINAR":
                        ejecuta("UPDATE HUB_MailboxMensajes SET Eliminado = 1, Carpeta = %s, IdCuenta = %s WHERE Id = %s",
                                (carpeta_final, id_cuenta_destino, mid))
                    else:
                        ejecuta("UPDATE HUB_MailboxMensajes SET Carpeta = %s, IdCuenta = %s WHERE Id = %s",
                                (carpeta_final, id_cuenta_destino, mid))
                except Exception as upd_exc:
                    try:
                        fila = una("SELECT Id FROM HUB_MailboxMensajes WHERE IdCuenta = %s AND Carpeta = %s AND UID = %s",
                                   (id_cuenta_destino, carpeta_final, uid))
                        if fila and accion == "ELIMINAR":
                            ejecuta("UPDATE HUB_MailboxMensajes SET Eliminado = 1 WHERE Id = %s", (fila["Id"],))
                        ejecuta("DELETE FROM HUB_MailboxMensajes WHERE Id = %s", (mid,))
                    except Exception:
                        pass
                    return True
                return True

            # Misma cuenta (comportamiento original)
            if accion == "ARCHIVAR":
                cliente.select_folder(carpeta)
                cliente.move_message(uid, destino)
                try:
                    ejecuta("UPDATE HUB_MailboxMensajes SET Carpeta = %s WHERE Id = %s",
                            (destino, mid))
                except Exception as upd_exc:
                    try:
                        ejecuta("DELETE FROM HUB_MailboxMensajes WHERE Id = %s", (mid,))
                    except Exception:
                        pass
                    return True
                return True

            if accion == "ELIMINAR":
                cliente.select_folder(carpeta)
                cliente.delete_message(uid)
                try:
                    ejecuta("UPDATE HUB_MailboxMensajes SET Eliminado = 1, Carpeta = %s WHERE Id = %s",
                            (destino, mid))
                except Exception as upd_exc:
                    try:
                        fila = una("SELECT Id FROM HUB_MailboxMensajes WHERE IdCuenta = %s AND Carpeta = %s AND UID = %s",
                                   (cid, destino, uid))
                        if fila:
                            ejecuta("UPDATE HUB_MailboxMensajes SET Eliminado = 1 WHERE Id = %s", (fila["Id"],))
                        ejecuta("DELETE FROM HUB_MailboxMensajes WHERE Id = %s", (mid,))
                    except Exception:
                        pass
                    return True
                return True

            if accion == "SPAM":
                destino_final = destino_spam or destino
                if not destino_final:
                    print(f"[filtros] regla {regla.get('Id')}: SPAM sin carpeta de destino")
                    return False
                cliente.select_folder(carpeta)
                cliente.move_message(uid, destino_final)
                # Usar una sola sentencia SQL que maneja el caso de duplicado
                try:
                    ejecuta("UPDATE HUB_MailboxMensajes SET Carpeta = %s WHERE Id = %s",
                            (destino_final, mid))
                except Exception as upd_exc:
                    # Cualquier error (duplicate key, etc.): el mensaje ya está en el destino
                    try:
                        ejecuta("DELETE FROM HUB_MailboxMensajes WHERE Id = %s", (mid,))
                    except Exception:
                        pass
                    return True
                return True

        if accion == "ETIQUETAR":
            etiqueta = (regla.get("Etiqueta") or "").strip()[:60]
            if not etiqueta:
                print(f"[filtros] regla {regla.get('Id')}: ETIQUETAR sin etiqueta")
                return False
            actuales = [e.strip() for e in (mensaje.get("Etiqueta") or "").split(",")
                        if e.strip()]
            if etiqueta.lower() in [e.lower() for e in actuales]:
                return False        # ya está: no cuenta como aplicación
            actuales.append(etiqueta)
            # Solo local: IMAP no tiene etiquetas y la columna la lee únicamente
            # la app. Es una limitación consciente, no un olvido.
            ejecuta("UPDATE HUB_MailboxMensajes SET Etiqueta = %s WHERE Id = %s",
                    (", ".join(actuales)[:60], mid))
            return True

    except Exception as exc:
        # Cualquier error (duplicate key, IMAP, etc.): se omite silenciosamente
        # para no saturar el log con warnings.
        return False

    print(f"[filtros] acción desconocida, se ignora: {accion}")
    return False


# ═══════════════════════════════════════════════════════════════════════════════
# Aplicación por cuenta
# ═══════════════════════════════════════════════════════════════════════════════

def aplicar_reglas_de_cuenta(cliente, cuenta: dict, ids_nuevos=None) -> dict:
    """
    Aplica las reglas activas a los mensajes nuevos de UNA cuenta.

    `ids_nuevos` son los `Id` que este ciclo acaba de indexar. Si viene `None`
    (llamada manual desde el panel) se toman los últimos 200 sin procesar —
    NUNCA todo el índice: la primera vez que alguien activa una regla "archivar",
    aplicarla al backlog entero movería años de historial de la cuenta de golpe.

    Devuelve {evaluados, aplicadas, notificadas, auto_respuestas}.
    """
    resumen = {"evaluados": 0, "aplicadas": 0, "notificadas": 0,
               "auto_respuestas": 0, "tocados": []}
    tocados = set()
    cid = cuenta["Id"]

    # Las reglas son POR USUARIO, no por cuenta: si tres personas comparten una
    # casilla, cada una filtra distinto. Y solo las de quienes tienen la cuenta
    # asignada: una regla de otra persona no se ejecuta en un buzón ajeno.
    # Excepción: una regla con `IdCuenta` (las crea el sistema / IA) aplica SOLO
    # a esa cuenta, aunque su dueño no esté vinculado a ella.
    reglas = filas(
        "SELECT r.Id, r.IdUsuario, r.Prioridad, r.Campo, r.Operador, r.Valor, "
        "       r.Accion, r.Etiqueta, r.LimiteEjecuciones, r.Expira, "
        "       r.AdjuntosPdf, r.ResumenIa "
        "FROM HUB_MailboxReglas r "
        "LEFT JOIN HUB_MailboxCuentasLinks l ON l.IdUsuario = r.IdUsuario AND l.IdCuenta = %s "
        "WHERE r.Activa = 1 "
        "  AND (r.Expira IS NULL OR r.Expira > GETDATE()) "
        "  AND ((r.IdCuenta IS NULL AND l.IdCuenta = %s) OR r.IdCuenta = %s) "
        "ORDER BY r.IdUsuario, r.Prioridad, r.Id",
        (cid, cid, cid),
    )

    # La lista de bloqueo es GLOBAL: aplica a todas las cuentas, aunque el
    # usuario que marcó el remitente no tenga asignado este buzón.
    from .triaje import bloqueos_activos, esta_bloqueado
    bloqueos = bloqueos_activos()

    # Permitidos (allowlist): tienen prioridad sobre bloqueos, reglas y IA.
    # Si la tabla aún no existe (migración pendiente), la lista sale vacía.
    try:
        from .ia_filtros import permitidos_activos, es_permitido
        permitidos = permitidos_activos(cid)
    except Exception:
        permitidos, es_permitido = [], None

    if not reglas and not bloqueos:
        resumen["tocados"] = sorted(tocados)
        return resumen

    candidatos = (_mensajes_por_id(ids_nuevos) if ids_nuevos
                  else filas(f"SELECT TOP (200) {_COLS} FROM HUB_MailboxMensajes "
                             f"WHERE IdCuenta = %s AND Eliminado = 0 "
                             f"ORDER BY FechaIngesta DESC", (cid,)))
    if not candidatos:
        return resumen

    # El destino de archivo se resuelve UNA vez por ciclo, no por mensaje: son dos
    # round trips IMAP por mensaje que se pueden hacer uno por ciclo.
    necesita_carpeta = any((r.get("Accion") or "").upper() in ("ARCHIVAR", "ELIMINAR")
                           for r in reglas)
    destino = ""
    if necesita_carpeta:
        # Archivado si existe; si no, papelera. Es mejor una regla "archivar"
        # que caiga a papelera que una regla que falle todos los días.
        destino = _carpeta_por_nombre(cliente, ("archivados", "archive", "papelera", "trash"))

    # La carpeta de spam se resuelve aparte y NO cae a un nombre inventado: si
    # el proveedor no tiene carpeta de spam, mover ahí crearía una carpeta
    # fantasma que el usuario no ve en su cliente y el correo "desaparecería"
    # de ECCSA. Preferimos que la regla no se aplique y seavise en el log.
    #
    # Los candidatos son en español e inglés porque el buzón de Hostinger está
    # en español ("Correo no deseado") y el de Gmail en inglés ("Spam").
    destino_spam = ""
    if bloqueos or any((r.get("Accion") or "").upper() == "SPAM" for r in reglas):
        destino_spam = _carpeta_por_nombre(cliente, (
            "spam", "junk", "junk e-mail", "correo no deseado", "no deseado",
            "desechados", "spam/quarantine",
        ))

    # Regla sintética para el bloqueo: así el movimiento usa el mismo camino que
    # una regla normal (MOVE real a la carpeta de spam) y no hay dos lógicas.
    REGLA_BLOQUEO = {"Id": None, "Accion": "SPAM", "Etiqueta": "bloqueado"}

    for mensaje in candidatos:
        resumen["evaluados"] += 1

        if permitidos and es_permitido is not None and \
                es_permitido(mensaje.get("RemitenteEmail"), permitidos):
            # Allowlist: no se mueve, no se bloquea y no va a la IA.
            continue

        if bloqueos and esta_bloqueado(mensaje.get("RemitenteEmail"), bloqueos):
            tocados.add(mensaje.get("Id"))
            if aplicar_accion(cliente, cuenta, mensaje, REGLA_BLOQUEO,
                              destino_spam, destino_spam):
                resumen["aplicadas"] += 1
            # Un remitente bloqueado no recibe auto-respuesta: contestarle
            # confirmaría que la dirección existe.
            continue

        for regla in reglas:
            if not coincide(mensaje, regla):
                continue
            tocados.add(mensaje.get("Id"))
            accion = (regla.get("Accion") or "").upper()
            if accion == "NOTIFICAR_WA":
                if _encolar_aviso_wa(mensaje, regla):
                    resumen["aplicadas"] += 1
                    resumen["notificadas"] += 1
                    _marcar_regla_wa(regla)
                # No mueve el mensaje, así que las demás reglas siguen: es la
                # misma razón por la que ETIQUETAR no corta la evaluación.
                continue
            if aplicar_accion(cliente, cuenta, mensaje, regla, destino, destino_spam):
                resumen["aplicadas"] += 1
                _marcar_regla(regla)
            # Solo ETIQUETAR deja seguir evaluando: las demás mueven el mensaje
            # y la siguiente regla lo movería otra vez.
            if accion not in ("ETIQUETAR", "NO_HACER"):
                break

        if not mensaje.get("Eliminado"):
            resumen["auto_respuestas"] += _responder_automaticamente(cuenta, mensaje)

    resumen["tocados"] = sorted(x for x in tocados if x is not None)
    return resumen


def _mensajes_por_id(ids) -> list:
    """
    Trae mensajes por id.

    Los ids vienen del sync (no del usuario) pero se filtran igual: el `Id` se
    mete en la consulta como lista de enteros. Sin este filtro, un id con texto
    dentro haría que la consulta fallara por todos los demás.
    """
    limpios = []
    for i in ids or ():
        try:
            limpios.append(int(i))
        except (TypeError, ValueError):
            continue
    if not limpios:
        return []
    marcas = ",".join(str(i) for i in limpios)
    return filas(f"SELECT {_COLS} FROM HUB_MailboxMensajes WHERE Id IN ({marcas})")


def _marcar_regla(regla: dict):
    """Contador de uso, para que la vista muestre qué reglas realmente sirven."""
    try:
        ejecuta("UPDATE HUB_MailboxReglas SET VecesEjecutada = VecesEjecutada + 1, "
                "UltimaEjecucion = GETDATE() WHERE Id = %s", (regla["Id"],))
    except Exception:
        pass


# ═══════════════════════════════════════════════════════════════════════════════
# Avisos de WhatsApp (NOTIFICAR_WA)
# ═══════════════════════════════════════════════════════════════════════════════

def _encolar_aviso_wa(mensaje: dict, regla: dict) -> bool:
    """
    Encola un aviso de WhatsApp y devuelve True si quedó uno NUEVO.

    El sync NO manda nada: deja la fila `PENDIENTE` y el proceso de WhatsApp la
    drena con sus reintentos. Así una caída de OpenWA no atrasa el correo.

    El `INSERT ... SELECT ... WHERE NOT EXISTS` y el índice único
    `(IdRegla, IdMensaje)` evitan que un mensaje reprocesado (otro ciclo, dos
    workers) deje dos avisos. El índice es la red de seguridad: la excepción se
    trata como "ya estaba", no como fallo.
    """
    rid, mid = regla.get("Id"), mensaje.get("Id")
    uid = regla.get("IdUsuario")
    if not rid or not mid or not uid:
        print(f"[filtros] NOTIFICAR_WA sin Id/IdMensaje/IdUsuario: "
              f"regla={rid} mensaje={mid} usuario={uid}")
        return False
    try:
        n = ejecuta(
            "INSERT INTO HUB_MailboxAvisosWa "
            "(IdRegla, IdMensaje, IdUsuario, Estado) "
            "SELECT %s, %s, %s, 'PENDIENTE' "
            "WHERE NOT EXISTS (SELECT 1 FROM HUB_MailboxAvisosWa "
            "                  WHERE IdRegla = %s AND IdMensaje = %s)",
            (rid, mid, uid, rid, mid),
        )
        return int(n or 0) > 0
    except Exception as exc:
        # Un aviso que no se pudo encolar no puede tumbar el sync ni las demás
        # reglas del mismo mensaje.
        print(f"[filtros] aviso WA no encolado (regla {rid}): {exc}")
        return False


def _marcar_regla_wa(regla: dict):
    """
    Cuenta la ejecución y, si la regla se agotó, la apaga en la MISMA sentencia.

    `LimiteEjecuciones` NULL o <= 0 significa sin límite. Dentro del UPDATE,
    `VecesEjecutada` es el valor viejo, así que `+ 1` es el conteo que acaba de
    quedar. Un límite de 1 apaga la regla en su primera ejecución.
    """
    if not regla.get("Id"):
        return
    try:
        ejecuta(
            "UPDATE HUB_MailboxReglas SET "
            "VecesEjecutada = VecesEjecutada + 1, "
            "UltimaEjecucion = GETDATE(), "
            "Activa = CASE "
            "  WHEN LimiteEjecuciones IS NOT NULL "
            "   AND LimiteEjecuciones > 0 "
            "   AND VecesEjecutada + 1 >= LimiteEjecuciones THEN 0 "
            "  ELSE Activa END "
            "WHERE Id = %s",
            (regla["Id"],),
        )
    except Exception as exc:
        # Si falla el contador, el aviso ya quedó encolado: el sync sigue.
        print(f"[filtros] regla {regla.get('Id')}: no pude marcar la ejecución: {exc}")


# ═══════════════════════════════════════════════════════════════════════════════
# Respuestas automáticas
# ═══════════════════════════════════════════════════════════════════════════════

def _responder_automaticamente(cuenta: dict, mensaje: dict) -> int:
    """
    Encola un auto-responder si toca. Devuelve 1 si encoló, 0 si no.
    """
    cid = cuenta["Id"]
    remite = (mensaje.get("RemitenteEmail") or "").strip()
    if not remite:
        return 0
    dominio = remite.split("@")[-1].lower()

    # ── Guarda 1: nunca a uno mismo ni al dominio propio ────────────────
    if remite.lower() in {c.lower() for c in correos_propios(cuenta)}:
        return 0
    if dominio in _DOMINIOS_PROPIOS:
        return 0

    respuestas = filas(
        "SELECT Id, IdUsuario, Mensaje, SoloFueraHorario, ExcepcionesDominio, EsDefault "
        "FROM HUB_MailboxRespuestasAuto "
        "WHERE Activa = 1 AND (IdCuenta = %s OR IdCuenta IS NULL)", (cid,))
    if not respuestas:
        return 0

    # ── Guarda 2: no en bucle ───────────────────────────────────────────
    mid = (mensaje.get("MessageId") or "").strip()
    if mid:
        ya = una("SELECT COUNT(*) AS n FROM HUB_MailboxColaEnvio "
                 "WHERE InResponderA = %s AND IdCuenta = %s", (mid, cid))
        if ya and int(ya.get("n") or 0) > 0:
            return 0

    # Específica de esta cuenta primero; si no, la predeterminada del usuario;
    # si no, la primera genérica. Un usuario puede tener varias y esta es la
    # prioridad documentada en la vista.
    elegible = (next((r for r in respuestas if r.get("IdCuenta") == cid), None)
                or next((r for r in respuestas if r.get("IdCuenta") is None
                         and r.get("EsDefault")), None)
                or next((r for r in respuestas if r.get("IdCuenta") is None), None))
    if not elegible:
        return 0

    # ── Guarda 3: exentos y horario ─────────────────────────────────────
    exentos = {d.strip().lower() for d in (elegible.get("ExcepcionesDominio") or "").split(",")
               if d.strip()}
    if dominio in exentos:
        return 0
    if elegible.get("SoloFueraHorario") and dentro_de_horario():
        return 0

    cuerpo = (elegible.get("Mensaje") or "").strip()
    if not cuerpo:
        return 0
    asunto = (mensaje.get("Asunto") or "").strip()

    html = (
        '<html><body style="font-family:sans-serif;font-size:14px;color:#222">'
        f'<p>{escapar(cuerpo).replace(chr(10), "<br>")}</p>'
        '<hr><p style="font-size:12px;color:#777">'
        f'Respuesta automática de {escapar(cuenta.get("Email") or "")}.</p>'
        "</body></html>"
    )
    texto = f"{cuerpo}\n\n-- \nRespuesta automática de {cuenta.get('Email') or ''}."

    try:
        # Sin `IdFirma`: un auto-responder con la firma del usuario parece un
        # correo de verdad, y eso es exactamente lo que no queremos.
        ejecuta(
            "INSERT INTO HUB_MailboxColaEnvio "
            "(IdCuenta, IdUsuario, Para, Asunto, HtmlSnapshot, TextoSnapshot, "
            " InResponderA, Estado, Creado) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, 'PENDIENTE', GETDATE())",
            (cid, elegible["IdUsuario"], remite,
             (f"RE: {asunto}" if asunto else "Respuesta automática")[:500],
             html, texto, mid or None),
        )
        try:
            ejecuta("UPDATE HUB_MailboxRespuestasAuto SET UltimoUso = GETDATE() WHERE Id = %s",
                    (elegible["Id"],))
        except Exception:
            pass
        print(f"[filtros] auto-respuesta encolada a {remite}")
        return 1
    except Exception as exc:
        print(f"[filtros] no pude encolar la auto-respuesta: {exc}")
        return 0


def correos_propios(cuenta: dict) -> list:
    """Las direcciones que cuentan como "nosotros" para esta cuenta."""
    correos = {cuenta.get("Email") or ""}
    if cuenta.get("Alias"):
        correos.add(cuenta["Alias"])
    return [c for c in correos if c]


def dentro_de_horario() -> bool:
    """
    Horario de oficina: L-V de 9:00 a 18:00.

    Usa la hora del contenedor (la del servidor). Si el contenedor corre en UTC la
    ventana se desplaza y las respuestas "fuera de horario" salen a destiempo.

    Es una limitación conocida y deliberada: corregirla exige calcular contra
    `America/Mexico_City` con tz-aware, y para el caso de uso —no molestar
    mientras la gente está trabajando— un desvío de un par de horas es tolerable.
    Corregirla cuando alguém reporte que su auto-respuesta llegó a las 9:15 de
    un lunes siendo las 8:15 reales.
    """
    import sys, os
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from tz_mx import now_mx
    ahora = now_mx()
    if ahora.weekday() >= 5:          # sábado, domingo
        return False
    return 9 <= ahora.hour < 18


def escapar(texto: str) -> str:
    """Escapa para meter texto del usuario dentro de HTML."""
    import html as _h
    return _h.escape(texto or "")