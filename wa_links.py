"""
Enlaces profundos a las apps del ecosistema
===========================================

Funciones **puras**: reciben un id o un folio y devuelven una URL. No leen la
base, no mandan nada y no dependen de la configuración: sirven igual en un
aviso de WhatsApp, en el resumen diario y en el panel.

Las rutas se verificaron contra los routers reales (2026-11-28):

  Field (`field/src/routes/`):
    /vales                      lista de vales
    /reportes/<id>              ficha del reporte
    /reportes/<id>/pdf          PDF del reporte
    /reportes/<id>/firma        firma en sitio
    /reportes/<id>/firma-remota firma remota
    /reportes                   lista de reportes
    /tickets                    tickets OxxoGas
    /kilometros                 kilómetros
    /remisiones/<id>            ficha de la remisión

  Admon (`admon/src/App.svelte`):
    /cotizaciones/<folio>       detalle de la cotización
    /clientes/<id>              ficha del cliente

Detalles que conviene no olvidar:

- Field **no** tiene ficha por vale: la lista `/vales` es el destino útil, así
  que `vale()` ignora el id a propósito (se conserva en la firma para el día
  que exista una ruta por vale).
- Admon **no** tiene módulo de remisiones (viven en Field); por eso `remision()`
  apunta a Field, que es donde la ruta existe de verdad.
- Un id vacío devuelve la lista, no una URL rota con `//`.
"""
from urllib.parse import quote

FIELD = "https://field.ecc-sa.com.mx"
ADMON = "https://admon.ecc-sa.com.mx"


def _id(valor):
    """Id listo para una URL; '' si no vino nada."""
    texto = str(valor if valor is not None else "").strip()
    return quote(texto, safe="") if texto else ""


def _url(base, ruta, ident=""):
    return base + ruta + ("/" + ident if ident else "")


# ── Field ─────────────────────────────────────────────────────────────────────

def vale(vale_id=None):
    """Lista de vales de Field. Field no tiene ficha por id."""
    return _url(FIELD, "/vales")


def reporte(reporte_id):
    """Ficha del reporte de servicio."""
    return _url(FIELD, "/reportes", _id(reporte_id))


def reporte_pdf(reporte_id):
    """PDF del reporte de servicio."""
    return _url(FIELD, "/reportes", _id(reporte_id)) + "/pdf"


def firma(reporte_id, remota=False):
    """Pantalla de firma del reporte (en sitio o remota)."""
    sufijo = "/firma-remota" if remota else "/firma"
    return _url(FIELD, "/reportes", _id(reporte_id)) + sufijo


def ticket(ticket_id=None):
    """Tickets OxxoGas. Field no tiene ficha por id."""
    return _url(FIELD, "/tickets")


def kilometros():
    """Registro de kilómetros."""
    return _url(FIELD, "/kilometros")


def remision(remision_id):
    """Ficha de la remisión. Vive en Field, no en Admon."""
    return _url(FIELD, "/remisiones", _id(remision_id))


# ── Admon ─────────────────────────────────────────────────────────────────────

def cotizacion(folio):
    """Detalle de la cotización de materiales."""
    return _url(ADMON, "/cotizaciones", _id(folio))


def cliente(cliente_id):
    """Ficha del cliente."""
    return _url(ADMON, "/clientes", _id(cliente_id))
