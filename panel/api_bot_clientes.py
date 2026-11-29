"""
panel/api_bot_clientes.py — Clientes vinculados a un teléfono de WhatsApp
=========================================================================
Pestaña `Bot > Clientes` del SPA. Los datos viven en `HUB_ClientesWhatsapp`
(migración 0079) y la lógica en `wa_clientes.py`, que es la misma que usa el
bot para identificar a quien escribe.

  GET    /api/panel/bot/clientes            → lista de vínculos
  POST   /api/panel/bot/clientes            → {id_cliente, telefono, contacto?}
  DELETE /api/panel/bot/clientes/{id_cliente}[?telefono=]

Reglas (las mismas de `panel/api.py`):

  * Sesión + permiso `AccesoConfiguracion` en las tres rutas.
  * CSRF: `panel/api.py` ya lo exige en POST; en DELETE se comprueba aquí
    porque el despachador genérico solo mira POST.
  * Errores `{"error": "texto para la persona"}` con su código HTTP.
  * `wa_clientes` nunca lanza; si la base falla se responde 500 sin detalle.
"""
import logging
import urllib.parse

from . import api as _api
from . import db
from .api import registrar

log = logging.getLogger("panel.api.bot_clientes")

# Motivo de `wa_clientes` → código HTTP para el SPA.
CODIGOS = {
    "cliente_invalido": 400,
    "telefono_invalido": 400,
    "cliente_inexistente": 404,
    "telefono_en_uso": 409,
    "sin_base": 500,
}


# ── envoltorios (las pruebas los doblan) ─────────────────────────────────────
def _sesion(handler):
    return _api._sesion(handler)


def _csrf_ok(handler):
    return _api._csrf_ok(handler)


def _wa():
    import wa_clientes
    return wa_clientes


# ── utilidades ───────────────────────────────────────────────────────────────
def _query(handler):
    q = urllib.parse.urlsplit(getattr(handler, "path", "") or "").query
    return {k: v[0] for k, v in urllib.parse.parse_qs(q).items() if v}


def _log(user, accion):
    try:
        db.log_activity((user or {}).get("email"), "Panel Workers", accion)
    except Exception:
        log.warning("no se pudo registrar en la bitacora: %s", accion)


def _error(resultado, defecto):
    codigo = CODIGOS.get(resultado.get("motivo"), 400)
    return codigo, {"error": resultado.get("error") or defecto}


# ── rutas ────────────────────────────────────────────────────────────────────
def _listar(handler, params, cuerpo):
    _user, error = _sesion(handler)
    if error:
        return error

    items = _wa().listar()
    return 200, {"items": items, "total": len(items)}


def _alta(handler, params, cuerpo):
    user, error = _sesion(handler)
    if error:
        return error

    cuerpo = cuerpo if isinstance(cuerpo, dict) else {}
    id_cliente = str(cuerpo.get("id_cliente") or "").strip()
    telefono = str(cuerpo.get("telefono") or "").strip()
    contacto = str(cuerpo.get("contacto") or "").strip()

    resultado = _wa().vincular(id_cliente, telefono, contacto or None)
    if not resultado.get("ok"):
        return _error(resultado, "No se pudo guardar el vínculo.")

    _log(user, f"Bot de WhatsApp: vincular {resultado.get('id')} "
               f"al teléfono {resultado.get('telefono')}")
    return 200, {
        "item": {
            "id": resultado.get("id"),
            "nombre": resultado.get("nombre"),
            "contacto": resultado.get("contacto"),
            "telefono": resultado.get("telefono"),
        }
    }


def _quitar(handler, params, cuerpo):
    user, error = _sesion(handler)
    if error:
        return error

    # El SPA manda el token en la cabecera, pero el despachador solo revisa
    # el CSRF de los POST: un DELETE sin esta comprobación sería un CSRF real.
    if not _csrf_ok(handler):
        return 403, {"error": "Token de seguridad inválido o caducado. "
                              "Recarga la página e intenta de nuevo."}

    id_cliente = str(params.get("id_cliente") or "").strip()
    if not id_cliente:
        return 400, {"error": "Falta el cliente."}

    telefono = (_query(handler).get("telefono") or "").strip()
    resultado = _wa().desvincular(id_cliente, telefono or None)
    if not resultado.get("ok"):
        return _error(resultado, "No se pudo quitar el vínculo.")

    _log(user, f"Bot de WhatsApp: desvincular {id_cliente}"
               + (f" del teléfono {telefono}" if telefono else ""))
    return 200, {"ok": True, "filas": resultado.get("filas", 0)}


registrar("GET", r"/api/panel/bot/clientes", _listar)
registrar("POST", r"/api/panel/bot/clientes", _alta)
registrar("DELETE", r"/api/panel/bot/clientes/(?P<id_cliente>[A-Za-z0-9_-]{1,20})",
          _quitar)
