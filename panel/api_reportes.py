"""panel/api_reportes.py - Reportes IT (bugs y mejoras reportados por usuarios)"""
import json
import logging

from . import auth, config, db
from .api import registrar

log = logging.getLogger("panel.api_reportes")


def _reportes(handler, params, cuerpo):
    """GET lista / POST crea reporte."""
    metodo = handler.command
    if metodo == "GET":
        estado = params.get("estado", [None])[0]
        app = params.get("app", [None])[0]
        limit = int(params.get("limit", [50])[0])
        return 200, {"reportes": db.listar_reportes(estado, app, limit)}

    if metodo == "POST":
        usuario = _usuario_email(handler)
        reporte = db.crear_reporte(
            usuario=usuario,
            app=cuerpo.get("app", "workersadmon"),
            pagina=cuerpo.get("pagina", ""),
            descripcion=cuerpo.get("descripcion", ""),
            screenshot=cuerpo.get("screenshot", ""),
            contexto=cuerpo.get("contexto", "{}")
        )
        return 201, {"id": reporte["id"], "mensaje": "Reporte creado."}

    return 405, {"error": "Método no permitido."}


def _reporte_detalle(handler, params, cuerpo):
    """GET/PUT de un reporte individual."""
    rid = int(params.get("id", [0])[0])
    if handler.command == "GET":
        r = db.obtener_reporte(rid)
        if not r:
            return 404, {"error": "Reporte no encontrado."}
        return 200, r
    if handler.command in ("PUT", "PATCH"):
        db.actualizar_reporte(rid, cuerpo)
        return 200, {"ok": True}
    return 405, {"error": "Método no permitido."}


def _reportes_kpis(handler, params, cuerpo):
    """KPIs de reportes para el dashboard."""
    return 200, db.kpis_reportes()


def _usuario_email(handler):
    # Primero intentar desde la cookie de sesión del panel
    user = None
    try:
        user = auth.get_user_from_cookie(handler)
    except Exception:
        pass
    if user:
        return user.get("email", "anonimo")
    # Si no hay cookie, leer el email del body (reportes desde Admon/Field)
    try:
        cuerpo = handler._read_json() if hasattr(handler, "_read_json") else {}
        email = (cuerpo.get("email") or "").strip()
        if email:
            return email
    except Exception:
        pass
    return "anonimo"


registrar("GET", r"/api/panel/reportes", _reportes)
registrar("POST", r"/api/panel/reportes", _reportes)
registrar("GET", r"/api/panel/reportes/(?P<id>\d+)", _reporte_detalle)
registrar("PUT", r"/api/panel/reportes/(?P<id>\d+)", _reporte_detalle)
registrar("PATCH", r"/api/panel/reportes/(?P<id>\d+)", _reporte_detalle)
registrar("GET", r"/api/panel/reportes/kpis", _reportes_kpis)