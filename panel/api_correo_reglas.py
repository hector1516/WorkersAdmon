"""
panel/api_correo_reglas.py — Reglas de correo creadas por WhatsApp
==================================================================
El bot puede crear reglas en `HUB_MailboxReglas` con `Accion='NOTIFICAR_WA'`:
cuando llega un correo que coincide, el worker de correo encola un aviso por
WhatsApp. Aquí el panel las lista y permite apagarlas sin entrar a Mailbox.

  GET  /api/panel/bot/correo-reglas
  POST /api/panel/bot/correo-reglas/{id}/cancelar

Reglas (las mismas de `panel/api.py`):

  * Sesión + permiso de panel (`_api._sesion`) y, además, `AccesoUsuarios`:
    apagar una regla es una decisión de administración, igual que Correo y
    Triaje.
  * El CSRF de todo POST ya lo valida `panel/api.py`.
  * Errores `{"error": "texto para la persona"}` con su código HTTP.
  * La migración 0059 agrega `LimiteEjecuciones` y `Expira`. Si todavía no se
    aplicó, la lista responde `{"items": [], "disponible": false}` en vez de
    reventar con un 500.
  * Nada de secretos: solo la regla y el nombre del usuario.
"""
import logging

from . import api as _api
from . import auth, db
from .api import registrar

log = logging.getLogger("panel.api.correo_reglas")

ADMIN_PERM = "AccesoUsuarios"
ACCION_WA = "NOTIFICAR_WA"
TABLA = "dbo.HUB_MailboxReglas"
LIMITE_MAX = 200


# ── datos (envoltorios para poder doblarlos en las pruebas) ──────────────────
def _rows(query, params=()):
    return db._rows(query, params)


def _execute(query, params=()):
    return db._execute(query, params)


# ── utilidades ───────────────────────────────────────────────────────────────
def _entero(valor, defecto=0):
    try:
        return int(str(valor).strip())
    except (TypeError, ValueError):
        return defecto


def _iso(valor):
    """DATE o DATETIME → texto ISO; cadena o None tal cual."""
    if hasattr(valor, "isoformat"):
        try:
            return valor.isoformat(timespec="seconds")
        except TypeError:
            return valor.isoformat()
    return valor


def _log(user, accion):
    try:
        db.log_activity((user or {}).get("email"), "Panel Workers", accion)
    except Exception:
        log.warning("no se pudo registrar en la bitacora: %s", accion)


def _admin(handler):
    """(user, None) con sesión y permiso de administración; error si no."""
    user, error = _api._sesion(handler)
    if error:
        return None, error
    if not auth.has_perm(user, ADMIN_PERM):
        return None, (403, {"error": "Solo un administrador con el permiso "
                                     "AccesoUsuarios puede ver y cancelar "
                                     "las reglas de correo."})
    return user, None


def _disponible():
    """True si la migración 0059 ya agregó las columnas nuevas a la tabla."""
    try:
        filas = _rows(
            "SELECT 1 FROM sys.columns "
            "WHERE object_id = OBJECT_ID(%s) AND name = 'LimiteEjecuciones'",
            (TABLA,))
    except Exception as e:
        log.warning("no se pudo comprobar el esquema de %s: %s", TABLA, e)
        return False
    return bool(filas)


def _fila(fila):
    """Fila de HUB_MailboxReglas → forma del SPA (sin nada interno)."""
    usuario = (fila.get("Usuario") or "").strip()
    return {
        "id": fila.get("Id"),
        "id_usuario": fila.get("IdUsuario"),
        "usuario": usuario or "Sin usuario",
        "campo": (fila.get("Campo") or "").strip(),
        "operador": (fila.get("Operador") or "").strip(),
        "valor": (fila.get("Valor") or "").strip(),
        "etiqueta": (fila.get("Etiqueta") or "").strip(),
        "limite_ejecuciones": fila.get("LimiteEjecuciones"),
        "expira": _iso(fila.get("Expira")),
        "activa": bool(fila.get("Activa")),
        "creado": _iso(fila.get("Creado")),
        "veces_ejecutada": fila.get("VecesEjecutada") or 0,
        "ultima_ejecucion": _iso(fila.get("UltimaEjecucion")),
    }


# ── lista ────────────────────────────────────────────────────────────────────
def _lista(handler, params, cuerpo):
    """GET /api/panel/bot/correo-reglas — reglas NOTIFICAR_WA, recientes primero."""
    _user, error = _admin(handler)
    if error:
        return error

    if not _disponible():
        return 200, {"items": [], "disponible": False}

    try:
        filas = _rows(
            "SELECT TOP (%s) r.Id, r.IdUsuario, r.Campo, r.Operador, r.Valor, "
            "       r.Etiqueta, r.LimiteEjecuciones, r.Expira, r.Activa, "
            "       r.Creado, r.VecesEjecutada, r.UltimaEjecucion, "
            "       u.Nombre AS Usuario "
            "FROM dbo.HUB_MailboxReglas r "
            "LEFT JOIN HUB_Users u ON u.Id = r.IdUsuario "
            "WHERE r.Accion = %s "
            "ORDER BY r.Activa DESC, r.Creado DESC, r.Id DESC",
            (LIMITE_MAX, ACCION_WA))
    except Exception as e:
        log.warning("no se pudieron leer las reglas de correo: %s", e)
        return 500, {"error": "No se pudieron leer las reglas de correo."}

    items = [_fila(f) for f in (filas or [])]
    return 200, {"items": items, "total": len(items), "disponible": True}


# ── cancelar ─────────────────────────────────────────────────────────────────
def _cancelar(handler, params, cuerpo):
    """POST /api/panel/bot/correo-reglas/{id}/cancelar — Activa = 0."""
    user, error = _admin(handler)
    if error:
        return error

    regla_id = _entero(params.get("id"))
    if regla_id <= 0:
        return 400, {"error": "La regla no es válida."}

    # Si la tabla todavía no existe, la regla tampoco: 404, nunca 500.
    try:
        filas = _rows(
            "SELECT Id, Accion, Activa FROM dbo.HUB_MailboxReglas "
            "WHERE Id = %s", (regla_id,))
    except Exception as e:
        log.warning("no se pudo leer la regla %s: %s", regla_id, e)
        return 404, {"error": "Esa regla ya no existe."}

    if not filas:
        return 404, {"error": "Esa regla ya no existe."}

    fila = filas[0]
    if (fila.get("Accion") or "").strip().upper() != ACCION_WA:
        return 404, {"error": "Esa regla ya no existe."}
    if not fila.get("Activa"):
        return 409, {"error": "Esa regla ya está apagada."}

    # `AND Activa = 1` cierra la carrera entre dos administradores.
    try:
        afectadas = _execute(
            "UPDATE dbo.HUB_MailboxReglas SET Activa = 0 "
            "WHERE Id = %s AND Activa = 1", (regla_id,))
    except Exception as e:
        log.warning("no se pudo cancelar la regla %s: %s", regla_id, e)
        return 500, {"error": "No se pudo cancelar la regla."}

    if not afectadas:
        return 409, {"error": "Esa regla ya está apagada."}

    _log(user, f"Regla de correo {regla_id} cancelada")
    return 200, {"ok": True, "id": regla_id, "activa": False}


registrar("GET", r"/api/panel/bot/correo-reglas", _lista)
registrar("POST", r"/api/panel/bot/correo-reglas/(?P<id>\d+)/cancelar",
          _cancelar)
