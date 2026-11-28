"""
panel/api_bot_admin.py — Preguntas y métricas del bot de WhatsApp
=================================================================
Complemento de `panel/api_bot.py` (que solo expone los interruptores de
Volt). Aquí vive la pantalla `/bot` del SPA:

  GET  /api/panel/bot/preguntas?estado=sin_respuesta|todas&limite=50
  POST /api/panel/bot/preguntas/{id}   ← {accion:"resolver"|"descartar",
                                           respuesta?}
  GET  /api/panel/bot/metricas?dias=7
  GET  /api/panel/bot/acciones?limite=50
  GET  /api/panel/bot/archivos

Las preguntas las escribe el bot en `HUB_BotPreguntas` (migración 0075); las
métricas las guarda `wa_metricas.py` en `HUB_BotMetricas` (migración 0076).
Las acciones (lo que el bot escribió en Field por WhatsApp) las registra
`wa_acciones.py` en `HUB_BotAcciones` (migración 0077): aquí solo se leen las
últimas 50 para la bitácora. Este módulo no manda mensajes.

Reglas (las mismas de `panel/api.py`):

  * Sesión + permiso `AccesoConfiguracion` (lo valida `api._sesion`).
  * El CSRF de todo POST ya lo comprueba `panel/api.py`.
  * Errores `{"error": "texto para la persona"}` con su código HTTP.
  * Nada de secretos: solo texto de preguntas y respuestas.
"""
import logging
import urllib.parse

from . import api as _api
from . import db
from .api import registrar

log = logging.getLogger("panel.api.bot_admin")

ESTADOS = ("sin_respuesta", "todas")
ACCIONES = ("resolver", "descartar")
LIMITE_DEFECTO = 50
LIMITE_MAX = 200
DIAS_DEFECTO = 7
DIAS_MAX = 90
MAX_RESPUESTA = 4000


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
    return valor.isoformat(timespec="seconds") if hasattr(valor, "isoformat") else valor


def _log(user, accion):
    try:
        db.log_activity((user or {}).get("email"), "Panel Workers", accion)
    except Exception:
        log.warning("no se pudo registrar en la bitacora: %s", accion)


def _fila_pregunta(fila):
    """Fila de HUB_BotPreguntas → forma del SPA (sin nada interno)."""
    usuario = (fila.get("Usuario") or "").strip()
    chat = (fila.get("ChatId") or "").strip()
    return {
        "id": fila.get("Id"),
        "chat_id": chat,
        "id_usuario": fila.get("IdUsuario"),
        "usuario": usuario or chat or "Sin usuario",
        "pregunta": (fila.get("Pregunta") or "").strip(),
        "respuesta": (fila.get("Respuesta") or "").strip(),
        "resuelta": bool(fila.get("Resuelta")),
        "fecha": _iso(fila.get("Fecha")),
        "modo": (fila.get("Modo") or "").strip(),
    }


# ── preguntas ────────────────────────────────────────────────────────────────
def _preguntas(handler, params, cuerpo):
    _user, error = _api._sesion(handler)
    if error:
        return error

    q = _query(handler)
    estado = (q.get("estado") or "sin_respuesta").strip().lower()
    if estado not in ESTADOS:
        return 400, {"error": "El estado debe ser 'sin_respuesta' o 'todas'."}

    limite = _entero(q.get("limite"), LIMITE_DEFECTO)
    limite = max(1, min(LIMITE_MAX, limite))

    filtro = "" if estado == "todas" else "WHERE ISNULL(p.Resuelta, 0) = 0 "
    try:
        filas = _rows(
            "SELECT TOP (%s) p.Id, p.ChatId, p.IdUsuario, p.Pregunta, "
            "       p.Respuesta, p.Resuelta, p.Fecha, p.Modo, u.Nombre AS Usuario "
            "FROM HUB_BotPreguntas p "
            "LEFT JOIN HUB_Users u ON u.Id = p.IdUsuario "
            f"{filtro}"
            "ORDER BY p.Fecha DESC, p.Id DESC", (limite,))
    except Exception as e:
        log.warning("no se pudieron leer las preguntas del bot: %s", e)
        return 500, {"error": "No se pudieron leer las preguntas del bot."}

    items = [_fila_pregunta(f) for f in (filas or [])]
    return 200, {"items": items, "total": len(items), "estado": estado,
                 "limite": limite}


def _accion(handler, params, cuerpo):
    user, error = _api._sesion(handler)
    if error:
        return error

    pregunta_id = _entero(params.get("id"))
    if pregunta_id <= 0:
        return 400, {"error": "La pregunta no es válida."}

    cuerpo = cuerpo if isinstance(cuerpo, dict) else {}
    accion = str(cuerpo.get("accion") or "").strip().lower()
    if accion not in ACCIONES:
        return 400, {"error": "La acción debe ser 'resolver' o 'descartar'."}

    respuesta = str(cuerpo.get("respuesta") or "").strip()[:MAX_RESPUESTA]

    try:
        if respuesta:
            filas = _execute(
                "UPDATE HUB_BotPreguntas SET Resuelta = 1, Respuesta = %s "
                "WHERE Id = %s", (respuesta, pregunta_id))
        else:
            filas = _execute(
                "UPDATE HUB_BotPreguntas SET Resuelta = 1 WHERE Id = %s",
                (pregunta_id,))
    except Exception as e:
        log.warning("no se pudo actualizar la pregunta %s: %s", pregunta_id, e)
        return 500, {"error": "No se pudo actualizar la pregunta."}

    if not filas:
        return 404, {"error": "Esa pregunta ya no existe."}

    _log(user, f"Bot de WhatsApp: pregunta {pregunta_id} {accion}")
    return 200, {"ok": True, "id": pregunta_id, "accion": accion}


# ── métricas ─────────────────────────────────────────────────────────────────
def _metricas(handler, params, cuerpo):
    _user, error = _api._sesion(handler)
    if error:
        return error

    dias = _entero(_query(handler).get("dias"), DIAS_DEFECTO)
    dias = max(1, min(DIAS_MAX, dias))

    # Se importa por demanda, igual que los clientes de OpenWA: las pruebas
    # doblan `wa_metricas.resumen` sin abrir SQL Server.
    try:
        from wa_metricas import resumen
        datos = resumen(dias=dias)
    except Exception as e:
        log.warning("no se pudieron leer las métricas del bot: %s", e)
        datos = {"preguntas": 0, "respondidas": 0, "escaladas": 0,
                 "ia_ok": 0, "ia_error": 0, "por_dia": [], "por_usuario": []}

    datos = dict(datos or {})
    datos["dias"] = dias
    # Uso de IA del día: es lo que permite presupuestar y ver si el tope frena.
    try:
        from wa_ia_uso import resumen as resumen_ia
        datos["ia_uso"] = resumen_ia()
    except Exception as e:
        log.warning("no se pudo leer el uso de IA: %s", e)
        datos["ia_uso"] = {"llamadas": 0, "maximo": 0, "restante": 0,
                           "por_proveedor": [], "por_motivo": []}
    return 200, datos


# ── acciones ejecutadas ──────────────────────────────────────────────────────
def _fila_accion(fila):
    """
    Fila de HUB_BotAcciones → forma del SPA.

    `Datos` es el JSON del flujo. Solo se expone lo que sirve para la
    bitácora: el resultado y cuándo se cerró. Nada de rutas de archivos ni de
    datos del vale.
    """
    import json

    crudo = fila.get("Datos") or ""
    datos = {}
    try:
        datos = json.loads(crudo) if crudo else {}
    except Exception:
        datos = {}
    if not isinstance(datos, dict):
        datos = {}
    usuario = (fila.get("Usuario") or "").strip()
    chat = (fila.get("ChatId") or "").strip()
    return {
        "id": fila.get("Id"),
        "chat_id": chat,
        "id_usuario": fila.get("IdUsuario"),
        "usuario": usuario or chat or "Sin usuario",
        "accion": (fila.get("Accion") or "").strip(),
        "paso": (fila.get("Paso") or "").strip(),
        "resultado": str(datos.get("resultado") or "").strip(),
        "ticket": datos.get("ticket"),
        "creado": _iso(fila.get("Creado")),
        "actualizado": _iso(fila.get("Actualizado")),
    }


def _acciones(handler, params, cuerpo):
    """GET /api/panel/bot/acciones — últimos 50 pasos del bot que escriben."""
    _user, error = _api._sesion(handler)
    if error:
        return error

    limite = _entero(_query(handler).get("limite"), LIMITE_DEFECTO)
    limite = max(1, min(LIMITE_MAX, limite))
    try:
        filas = _rows(
            "SELECT TOP (%s) a.Id, a.ChatId, a.IdUsuario, a.Accion, a.Paso, "
            "       a.Datos, a.Creado, a.Actualizado, u.Nombre AS Usuario "
            "FROM HUB_BotAcciones a "
            "LEFT JOIN HUB_Users u ON u.Id = a.IdUsuario "
            "ORDER BY a.Id DESC", (limite,))
    except Exception as e:
        log.warning("no se pudieron leer las acciones del bot: %s", e)
        return 500, {"error": "No se pudieron leer las acciones del bot."}

    items = [_fila_accion(f) for f in (filas or [])]
    return 200, {"items": items, "total": len(items), "limite": limite}


# ── índice local de archivos ─────────────────────────────────────────────────
def _archivos(handler, params, cuerpo):
    """GET /api/panel/bot/archivos — estado del índice del buscador."""
    _user, error = _api._sesion(handler)
    if error:
        return error

    # Se importa por demanda, igual que `wa_metricas`: las pruebas doblan el
    # estado sin abrir SQLite.
    try:
        from wa_indice_busqueda import estado
        return 200, dict(estado() or {})
    except Exception as e:
        log.warning("no se pudo leer el índice de archivos: %s", e)
        return 500, {"error": "No se pudo leer el índice de archivos."}


registrar("GET", r"/api/panel/bot/preguntas", _preguntas)
registrar("POST", r"/api/panel/bot/preguntas/(?P<id>\d+)", _accion)
registrar("GET", r"/api/panel/bot/metricas", _metricas)
registrar("GET", r"/api/panel/bot/acciones", _acciones)
registrar("GET", r"/api/panel/bot/archivos", _archivos)
