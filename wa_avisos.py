"""
Catálogo de avisos proactivos (capa de datos)
=============================================

`pendientes(conn)` junta lo que **falta o está a punto de vencerse** en todos
los módulos y lo devuelve en una lista uniforme:

    {"tipo": "vale_sin_comprobar", "titulo": "...", "detalle": "...",
     "link": "https://...", "clave": "vale-sin-comprobar:12"}

Avisos incluidos:

  1. `vale_generado`         vale GENERADO hoy (el aviso de que ya salió el QR).
  2. `saldo_bajo`            saldo GoVale por debajo de `govale_umbral`.
  3. `reporte_sin_firma`     reporte fuera de borrador sin firma, pasado
                             `wa_avisos_firma_horas`.
  4. `ticket_sin_vale`       ticket OxxoGas sin vale, pasado
                             `wa_avisos_ticket_horas`.
  5. `cotizacion_sin_seguimiento`  cotización con `Color = 0` y más de
                             `wa_avisos_cotizacion_dias` días.
  6. `vale_sin_comprobar`    vale GENERADO sin ticket, pasado
                             `wa_avisos_vale_horas` (default 48 h).

**Esto no manda nada.** El envío y el dedupe siguen en sus dueños
(`wa_recordatorios`, `openwa_alerts`, `cron_avisos_push`). Este módulo solo
describe lo que existe ahora para que el panel o el resumen diario lo pinten;
duplicar el recordatorio aquí volvería a mandar el mismo aviso por dos caminos.

Contrato:

    pendientes(conn, ahora=None, cfg=None) -> list[dict]

- `conn`: conexión abierta (la presta el caller). Si es None se abre y se
  cierra una, igual que en `wa_pendientes`.
- `ahora`: datetime naive en hora de México; en producción `tz_mx.now_mx()`.
- `cfg`: diccionario ya resuelto (opcional).
- **Nunca lanza**: si una consulta falla, ese tipo de aviso no aparece y los
  demás siguen. Ordenado por tipo y clave.

    python -m py_compile wa_avisos.py
    python -m unittest tests.test_wa_avisos -v
"""
from datetime import datetime, timedelta

from tz_mx import now_mx

import wa_links

MESES = ("ene", "feb", "mar", "abr", "may", "jun",
         "jul", "ago", "sep", "oct", "nov", "dic")

# Tope de avisos por tipo: el panel no necesita 400 filas y la consulta no
# debe traerse el historial completo por un resumen.
LIMITE_POR_TIPO = 20

# Claves de configuración y sus omisiones. Son propias de este módulo: los
# recordatorios existentes conservan sus tiempos (`wa_rec_vale_horas`, etc.).
CLAVES_CONFIG = (
    "govale_saldo",
    "govale_umbral",
    "wa_avisos_firma_horas",
    "wa_avisos_ticket_horas",
    "wa_avisos_vale_horas",
    "wa_avisos_cotizacion_dias",
)

DEFAULTS = {
    "saldo_min": 2000.0,
    "firma_horas": 24,
    "ticket_horas": 24,
    "vale_horas": 48,
    "cotizacion_dias": 7,
}

SQL_CONFIG = (
    "SELECT Clave, CAST(Valor AS VARCHAR(200)) FROM HUB_Config "
    "WHERE Clave IN (%s, %s, %s, %s, %s, %s)"
)

SQL_VALE_GENERADO = (
    "SELECT TOP {limite} Id, MontoUnit, FechaSolicitud FROM HUB_SolicitudVales "
    "WHERE Estatus = 'GENERADO' AND FechaSolicitud >= %s "
    "ORDER BY Id DESC"
)

SQL_VALE_SIN_COMPROBAR = (
    "SELECT TOP {limite} v.Id, v.MontoUnit, v.FechaSolicitud "
    "FROM HUB_SolicitudVales v "
    "WHERE v.Estatus = 'GENERADO' AND v.FechaSolicitud <= %s "
    "  AND NOT EXISTS (SELECT 1 FROM HUB_OxxoGasTickets t "
    "                  WHERE t.IdSolicitudVale = v.Id) "
    "ORDER BY v.FechaSolicitud, v.Id"
)

SQL_REPORTES_SIN_FIRMA = (
    "SELECT TOP {limite} IdReporte, Folio, Cliente, Fecha FROM ReportesServicio "
    "WHERE ISNULL(Eliminado, 0) = 0 AND Estatus <> 'Firmado' "
    "  AND Fecha <= %s "
    "ORDER BY Fecha, IdReporte"
)

SQL_TICKETS_SIN_VALE = (
    "SELECT TOP {limite} Id, FolioTicket, FechaRegistro FROM HUB_OxxoGasTickets "
    "WHERE IdSolicitudVale IS NULL AND FechaRegistro <= %s "
    "ORDER BY FechaRegistro, Id"
)

SQL_COTIZACIONES = (
    "SELECT TOP {limite} I.Folio, C.Cliente, I.Fecha "
    "FROM IndiceMateriales I "
    "LEFT JOIN Clientes C ON C.IdCliente = I.IdCliente "
    "WHERE I.Color = 0 AND I.Fecha < %s "
    "ORDER BY I.Fecha, I.Folio"
)


# ── Utilidades ───────────────────────────────────────────────────────────────

def _log(mensaje):
    print(f"[wa_avisos] {mensaje}", flush=True)


def _sql(plantilla):
    """Rellena el tope del TOP. No se usa `%` porque el SQL ya lleva `%s`."""
    return plantilla.format(limite=LIMITE_POR_TIPO)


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


def _una(conn, sql, params):
    cur = conn.cursor()
    try:
        cur.execute(sql, params)
        return cur.fetchone()
    finally:
        try:
            cur.close()
        except Exception:
            pass


def _ent(valor, defecto, minimo=1):
    try:
        return max(minimo, int(str(valor).strip()))
    except (TypeError, ValueError):
        return defecto


def _num(valor, defecto):
    try:
        return float(str(valor).strip())
    except (TypeError, ValueError):
        return defecto


def _fecha(valor):
    """Fecha corta en español: «26 nov» (o «26 nov 2026» si es otro año)."""
    momento = valor
    if isinstance(momento, datetime):
        return f"{momento.day} {MESES[momento.month - 1]}"
    texto = str(valor or "").strip()
    if not texto:
        return "sin fecha"
    for formato in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            momento = datetime.strptime(texto[:19], formato)
            return f"{momento.day} {MESES[momento.month - 1]}"
        except ValueError:
            continue
    return "sin fecha"


def _dinero(valor):
    try:
        return f"${float(valor or 0):,.2f}"
    except (TypeError, ValueError):
        return "$0.00"


def _texto(valor, limite=120):
    return " ".join(str(valor or "").split())[:limite]


# ── Configuración ────────────────────────────────────────────────────────────

def leer_config(conn):
    """Valores de `HUB_Config` con sus omisiones (nunca lanza)."""
    valores = {}
    try:
        for fila in _filas(conn, SQL_CONFIG, CLAVES_CONFIG):
            valores[str(fila[0])] = str(fila[1] if fila[1] is not None else "").strip()
    except Exception as exc:
        _log(f"no se pudo leer HUB_Config: {exc}")

    return {
        "saldo": _num(valores.get("govale_saldo"), 0.0),
        "saldo_min": _num(valores.get("govale_umbral"), DEFAULTS["saldo_min"]),
        "firma_horas": _ent(valores.get("wa_avisos_firma_horas"),
                            DEFAULTS["firma_horas"]),
        "ticket_horas": _ent(valores.get("wa_avisos_ticket_horas"),
                             DEFAULTS["ticket_horas"]),
        "vale_horas": _ent(valores.get("wa_avisos_vale_horas"),
                           DEFAULTS["vale_horas"]),
        "cotizacion_dias": _ent(valores.get("wa_avisos_cotizacion_dias"),
                                DEFAULTS["cotizacion_dias"]),
    }


# ── Detectores ───────────────────────────────────────────────────────────────

def _aviso(tipo, titulo, detalle, link, clave):
    return {"tipo": tipo, "titulo": titulo, "detalle": detalle,
            "link": link, "clave": clave}


def _detectar_vale_generado(conn, cfg, ahora):
    desde = datetime(ahora.year, ahora.month, ahora.day)
    salida = []
    for fila in _filas(conn, _sql(SQL_VALE_GENERADO), (desde,)):
        vale_id = fila[0]
        salida.append(_aviso(
            "vale_generado", "Vale generado",
            f"Vale #{vale_id} de {_dinero(fila[1])} del {_fecha(fila[2])}",
            wa_links.vale(vale_id), f"vale-generado:{vale_id}"))
    return salida


def _detectar_saldo_bajo(conn, cfg, ahora):
    saldo = cfg.get("saldo") or 0.0
    umbral = cfg.get("saldo_min") or DEFAULTS["saldo_min"]
    if saldo <= 0 or saldo >= umbral:
        return []
    return [_aviso(
        "saldo_bajo", "Saldo GoVale bajo",
        f"Saldo {_dinero(saldo)} por debajo de {_dinero(umbral)}",
        wa_links.vale(), "saldo:govale")]


def _detectar_reporte_sin_firma(conn, cfg, ahora):
    corte = ahora - timedelta(hours=cfg["firma_horas"])
    salida = []
    for fila in _filas(conn, _sql(SQL_REPORTES_SIN_FIRMA), (corte,)):
        reporte_id, folio, cliente, fecha = fila[:4]
        salida.append(_aviso(
            "reporte_sin_firma", "Reporte sin firma",
            f"{_texto(folio) or 'sin folio'} · {_texto(cliente) or 'sin cliente'}"
            f" · {_fecha(fecha)}",
            wa_links.firma(reporte_id), f"reporte-sin-firma:{reporte_id}"))
    return salida


def _detectar_ticket_sin_vale(conn, cfg, ahora):
    corte = ahora - timedelta(hours=cfg["ticket_horas"])
    salida = []
    for fila in _filas(conn, _sql(SQL_TICKETS_SIN_VALE), (corte,)):
        ticket_id, folio, fecha = fila[:3]
        salida.append(_aviso(
            "ticket_sin_vale", "Ticket sin vale",
            f"Ticket {_texto(folio) or '#' + str(ticket_id)} · {_fecha(fecha)}",
            wa_links.ticket(ticket_id), f"ticket-sin-vale:{ticket_id}"))
    return salida


def _detectar_cotizacion(conn, cfg, ahora):
    corte = ahora - timedelta(days=cfg["cotizacion_dias"])
    salida = []
    for fila in _filas(conn, _sql(SQL_COTIZACIONES), (corte,)):
        folio, cliente, fecha = fila[:3]
        salida.append(_aviso(
            "cotizacion_sin_seguimiento", "Cotización sin seguimiento",
            f"{_texto(folio) or 'sin folio'} · {_texto(cliente) or 'sin cliente'}"
            f" · {_fecha(fecha)}",
            wa_links.cotizacion(folio), f"cotizacion-sin-seguimiento:{folio}"))
    return salida


def _detectar_vale_sin_comprobar(conn, cfg, ahora):
    corte = ahora - timedelta(hours=cfg["vale_horas"])
    salida = []
    for fila in _filas(conn, _sql(SQL_VALE_SIN_COMPROBAR), (corte,)):
        vale_id, monto, fecha = fila[:3]
        salida.append(_aviso(
            "vale_sin_comprobar", "Vale sin comprobante",
            f"Vale #{vale_id} de {_dinero(monto)} del {_fecha(fecha)}",
            wa_links.vale(vale_id), f"vale-sin-comprobar:{vale_id}"))
    return salida


DETECTORES = (
    ("vale_generado", _detectar_vale_generado),
    ("saldo_bajo", _detectar_saldo_bajo),
    ("reporte_sin_firma", _detectar_reporte_sin_firma),
    ("ticket_sin_vale", _detectar_ticket_sin_vale),
    ("cotizacion_sin_seguimiento", _detectar_cotizacion),
    ("vale_sin_comprobar", _detectar_vale_sin_comprobar),
)


# ── API ──────────────────────────────────────────────────────────────────────

def pendientes(conn=None, ahora=None, cfg=None):
    """
    Lista uniforme de avisos vivos. Nunca lanza y nunca manda nada.
    """
    ahora = ahora or now_mx()
    propio = conn is None
    if propio:
        try:
            import eccsa_db
            conn = eccsa_db.get_connection()
        except Exception as exc:
            _log(f"sin conexión: {exc}")
            return []

    try:
        cfg = cfg or leer_config(conn)
        salida = []
        for nombre, detector in DETECTORES:
            try:
                salida.extend(detector(conn, cfg, ahora))
            except Exception as exc:
                _log(f"{nombre}: {exc}")
        salida.sort(key=lambda a: (a["tipo"], a["clave"]))
        return salida
    finally:
        if propio:
            try:
                conn.close()
            except Exception:
                pass
