"""
panel/api_bot_asistencia.py — Justificaciones de asistencia pedidas por WhatsApp
===============================================================================
El bot guarda en `HUB_AsistenciaJustificaciones` (migración 0080) la solicitud
de quien llegó tarde o faltó, siempre en estado PENDIENTE y con
`Origen='WHATSAPP'`. Aquí un administrador la ve y la resuelve. La asistencia
calculada (`HUB_AsistenciaDiaria`) **no se toca**: este módulo solo cambia el
estado de la solicitud.

  GET  /api/panel/bot/justificaciones?estado=PENDIENTE&limite=100
  POST /api/panel/bot/justificaciones/{id}   ← {estado:"APROBADA"|"RECHAZADA",
                                                  nota?}
  GET  /api/panel/bot/justificaciones/resumen

Reglas (las mismas de `panel/api.py`):

  * Sesión + permiso de panel (`_api._sesion`) y, además, permiso de
    administración `AccesoUsuarios`: resolver una justificación es una decisión
    de jefe, no una consulta de la pantalla de Asistencia.
  * CSRF: `panel/api.py` ya lo exige en todo POST.
  * Una justificación resuelta no se vuelve a resolver: la comprobación se
    repite en el UPDATE (`AND Estado = 'PENDIENTE'`) para que dos
    administradores simultáneos no se pisen.
  * Errores `{"error": "texto para la persona"}` con su código HTTP.
  * La nota se guarda en `Observaciones`; nunca se escribe en la bitácora.
"""
import datetime
import logging
import urllib.parse

from . import api as _api
from . import auth, db
from .api import registrar

log = logging.getLogger("panel.api.bot_asistencia")

# Permiso de administración: el mismo de Triaje y Usuarios. La pestaña
# Asistencia (`AccesoDeteccionRed`) es de consulta; decidir sobre una
# justificación es de quien administra.
ADMIN_PERM = "AccesoUsuarios"

ESTADOS = ("PENDIENTE", "APROBADA", "RECHAZADA", "TODAS")
RESOLUCIONES = ("APROBADA", "RECHAZADA")
LIMITE_DEFECTO = 100
LIMITE_MAX = 200
MAX_NOTA = 500


# ── datos (envoltorios para poder doblarlos en las pruebas) ──────────────────
def _rows(query, params=()):
    return db._rows(query, params)


def _execute(query, params=()):
    return db._execute(query, params)


# ── utilidades ───────────────────────────────────────────────────────────────
def _query(handler):
    q = urllib.parse.urlsplit(getattr(handler, "path", "") or "").query
    return {k: v[0] for k, v in urllib.parse.parse_qs(q).items() if v}


def _entero(valor, defecto=0):
    try:
        return int(str(valor).strip())
    except (TypeError, ValueError):
        return defecto


def _iso(valor):
    """DATE o DATETIME → texto ISO (sin inventar zona: la BD ya da hora local)."""
    if isinstance(valor, datetime.datetime):
        return valor.isoformat(timespec="seconds")
    if hasattr(valor, "isoformat"):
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
        return None, (403, {"error": "Solo un administrador puede resolver "
                                     "las justificaciones de asistencia."})
    if not (user or {}).get("id"):
        return None, (403, {"error": "Tu usuario no tiene un identificador "
                                     "válido para aprobar justificaciones."})
    return user, None


def _fila(fila):
    """Fila de HUB_AsistenciaJustificaciones → forma del SPA."""
    usuario = (fila.get("Usuario") or "").strip()
    return {
        "id": fila.get("Id"),
        "id_usuario": fila.get("IdUsuario"),
        "usuario": usuario or "Sin usuario",
        "fecha": _iso(fila.get("Fecha")),
        "tipo": (fila.get("Tipo") or "").strip(),
        "motivo": (fila.get("Motivo") or "").strip(),
        "estado": (fila.get("Estado") or "").strip().upper(),
        "origen": (fila.get("Origen") or "").strip().upper(),
        "creado": _iso(fila.get("FechaSolicitud")),
        "resuelto": _iso(fila.get("FechaResolucion")),
        "aprobador": (fila.get("Aprobador") or "").strip(),
        "nota": (fila.get("Observaciones") or "").strip(),
    }


# ── lista ────────────────────────────────────────────────────────────────────
def _justificaciones(handler, params, cuerpo):
    """GET /api/panel/bot/justificaciones — bandeja por estado."""
    user, error = _admin(handler)
    if error:
        return error

    q = _query(handler)
    estado = (q.get("estado") or "PENDIENTE").strip().upper()
    if estado not in ESTADOS:
        return 400, {"error": "El estado debe ser PENDIENTE, APROBADA, "
                              "RECHAZADA o TODAS."}

    limite = _entero(q.get("limite"), LIMITE_DEFECTO)
    limite = max(1, min(LIMITE_MAX, limite))

    filtro = "" if estado == "TODAS" else "WHERE j.Estado = %s "
    parametros = (limite,) if estado == "TODAS" else (limite, estado)
    try:
        filas = _rows(
            "SELECT TOP (%s) j.Id, j.IdUsuario, j.Fecha, j.Tipo, j.Motivo, "
            "       j.Estado, j.Origen, j.IdAprobador, j.FechaSolicitud, "
            "       j.FechaResolucion, j.Observaciones, "
            "       u.Nombre AS Usuario, a.Nombre AS Aprobador "
            "FROM HUB_AsistenciaJustificaciones j "
            "LEFT JOIN HUB_Users u ON u.Id = j.IdUsuario "
            "LEFT JOIN HUB_Users a ON a.Id = j.IdAprobador "
            f"{filtro}"
            "ORDER BY j.FechaSolicitud ASC, j.Id ASC", parametros)
    except Exception as e:
        log.warning("no se pudieron leer las justificaciones: %s", e)
        return 500, {"error": "No se pudieron leer las justificaciones."}

    items = [_fila(f) for f in (filas or [])]
    return 200, {"items": items, "total": len(items), "estado": estado,
                 "limite": limite}


# ── resolución ───────────────────────────────────────────────────────────────
def _resolver(handler, params, cuerpo):
    """POST /api/panel/bot/justificaciones/{id} — aprobar o rechazar."""
    user, error = _admin(handler)
    if error:
        return error

    justificacion_id = _entero(params.get("id"))
    if justificacion_id <= 0:
        return 400, {"error": "La justificación no es válida."}

    cuerpo = cuerpo if isinstance(cuerpo, dict) else {}
    estado = str(cuerpo.get("estado") or "").strip().upper()
    if estado not in RESOLUCIONES:
        return 400, {"error": "El estado debe ser APROBADA o RECHAZADA."}

    nota = str(cuerpo.get("nota") or "").strip()[:MAX_NOTA] or None

    try:
        filas = _rows(
            "SELECT Id, Estado FROM HUB_AsistenciaJustificaciones "
            "WHERE Id = %s", (justificacion_id,))
    except Exception as e:
        log.warning("no se pudo leer la justificación %s: %s",
                    justificacion_id, e)
        return 500, {"error": "No se pudo leer la justificación."}

    if not filas:
        return 404, {"error": "Esa justificación ya no existe."}

    actual = (filas[0].get("Estado") or "").strip().upper()
    if actual != "PENDIENTE":
        return 409, {"error": "Esa justificación ya fue resuelta y no se "
                              "puede cambiar."}

    try:
        filas_afectadas = _execute(
            "UPDATE HUB_AsistenciaJustificaciones "
            "SET Estado = %s, IdAprobador = %s, FechaResolucion = GETDATE(), "
            "    Observaciones = %s "
            "WHERE Id = %s AND Estado = 'PENDIENTE'",
            (estado, user.get("id"), nota, justificacion_id))
    except Exception as e:
        log.warning("no se pudo resolver la justificación %s: %s",
                    justificacion_id, e)
        return 500, {"error": "No se pudo actualizar la justificación."}

    if not filas_afectadas:
        # Otro administrador la resolvió entre el SELECT y el UPDATE.
        return 409, {"error": "Esa justificación ya fue resuelta por otra "
                              "persona."}

    _log(user, f"Asistencia: justificación {justificacion_id} "
               f"{estado.lower()}")
    return 200, {"ok": True, "id": justificacion_id, "estado": estado}


# ── resumen ──────────────────────────────────────────────────────────────────
def _resumen(handler, params, cuerpo):
    """GET /api/panel/bot/justificaciones/resumen — conteos por estado."""
    _user, error = _admin(handler)
    if error:
        return error

    datos = {"pendientes": 0, "aprobadas": 0, "rechazadas": 0, "total": 0}
    try:
        filas = _rows(
            "SELECT Estado, COUNT(*) AS Total "
            "FROM HUB_AsistenciaJustificaciones "
            "GROUP BY Estado", ())
    except Exception as e:
        log.warning("no se pudo leer el resumen de justificaciones: %s", e)
        return 500, {"error": "No se pudo leer el resumen de justificaciones."}

    claves = {"PENDIENTE": "pendientes", "APROBADA": "aprobadas",
              "RECHAZADA": "rechazadas"}
    for fila in (filas or []):
        estado = (fila.get("Estado") or "").strip().upper()
        clave = claves.get(estado)
        if not clave:
            continue
        cantidad = _entero(fila.get("Total"), 0)
        datos[clave] = cantidad
        datos["total"] += cantidad
    return 200, datos


registrar("GET", r"/api/panel/bot/justificaciones", _justificaciones)
registrar("GET", r"/api/panel/bot/justificaciones/resumen", _resumen)
registrar("POST", r"/api/panel/bot/justificaciones/(?P<id>\d+)", _resolver)
