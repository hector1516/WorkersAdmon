"""
Resumen de pendientes del dia para el bot de WhatsApp
=====================================================

`resumen(usuario_id, conn=None)` arma UN mensaje con todo lo que el usuario
registrado tiene pendiente hoy:

  1. Vales `GENERADO` sin comprobante (`HUB_OxxoGasTickets`).
  2. Lectura de kilometros de la semana, si tiene auto asignado y no la ha
     mandado desde el lunes a las 00:00 (regla de `wa_recordatorios`).
  3. Reportes de servicio en borrador donde participa como tecnico.
  4. Tickets de OxxoGas sin vale (`IdSolicitudVale IS NULL`).
  5. Cotizaciones de materiales sin seguimiento (`Color = 0` y mas de 7 dias),
     solo para quien puede verlas (`wa_politicas.puede_ver_cotizaciones`).

Contrato:

    resumen(usuario_id, conn=None) -> str

- Devuelve texto listo para WhatsApp, con vinetas de guion y fechas cortas.
- Sin pendientes: `SIN_PENDIENTES` («No tienes pendientes. Todo en orden.»).
- Maximo `LIMITE` caracteres; si sobra, se recorta con «y N mas».
- **Nunca lanza**: cada bloque va en su try/except. Si una consulta falla, ese
  bloque se omite y los demas siguen.
- No escribe nada y no manda nada: es solo lectura.

    python -m unittest tests.test_wa_pendientes -v
"""
from datetime import date, datetime, timedelta

from tz_mx import now_mx

LIMITE = 800
SIN_PENDIENTES = "No tienes pendientes. Todo en orden."
# Solo si ni siquiera se pudo abrir la base: decir "todo en orden" seria mentira.
MENSAJE_ERROR = ("No pude consultar tus pendientes en este momento; "
                 "intenta más tarde.")

MESES = ("ene", "feb", "mar", "abr", "may", "jun",
         "jul", "ago", "sep", "oct", "nov", "dic")

# Vales GENERADO del usuario a los que ningun ticket les ha puesto comprobante.
SQL_VALES = """
    SELECT COUNT(*), MIN(v.FechaSolicitud)
    FROM HUB_SolicitudVales v
    WHERE v.IdSolicitante = %s
      AND v.Estatus = 'GENERADO'
      AND NOT EXISTS (SELECT 1 FROM HUB_OxxoGasTickets t
                      WHERE t.IdSolicitudVale = v.Id)
"""

# El TOP 1 trae el folio mas reciente y, con COUNT(*) OVER (), el total.
SQL_REPORTES = """
    SELECT TOP 1 r.Folio, r.Cliente, COUNT(*) OVER ()
    FROM ReportesServicio r
    JOIN ReportesServicioTecnicos t ON t.IdReporte = r.IdReporte
    WHERE t.IdUsuario = %s
      AND r.Estatus = 'Borrador'
      AND ISNULL(r.Eliminado, 0) = 0
    ORDER BY r.Fecha DESC, r.IdReporte DESC
"""

SQL_TICKETS = """
    SELECT COUNT(*)
    FROM HUB_OxxoGasTickets
    WHERE IdUsuario = %s AND IdSolicitudVale IS NULL
"""

# Cotizaciones de materiales: el MISMO criterio del modulo de Admon.
SQL_COTIZACIONES = """
    SELECT COUNT(*), MIN(Fecha)
    FROM IndiceMateriales
    WHERE Color = 0 AND Fecha < %s AND Elaboro LIKE %s
"""

COTIZACIONES_DIAS = 7


# ─── Texto ───────────────────────────────────────────────────────────────────

def _entero(valor, defecto=0):
    try:
        return int(valor or 0)
    except (TypeError, ValueError):
        return defecto


def _a_fecha(valor):
    """`datetime` de lo que devuelva la base (datetime, date o texto)."""
    if isinstance(valor, datetime):
        return valor
    if isinstance(valor, date):
        return datetime(valor.year, valor.month, valor.day)
    texto = str(valor or "").strip()
    if not texto:
        return None
    for formato in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(texto[:19], formato)
        except ValueError:
            continue
    return None


def _corta(valor):
    """Fecha corta en espanol: «26 nov»."""
    momento = _a_fecha(valor)
    if momento is None:
        return "sin fecha"
    return f"{momento.day} {MESES[momento.month - 1]}"


def _plural(total, singular, plural):
    return f"{total} {singular if total == 1 else plural}"


# ─── Acceso a la base ────────────────────────────────────────────────────────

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


# ─── Bloques ─────────────────────────────────────────────────────────────────

def _bul_vales(conn, usuario_id):
    fila = _una(conn, SQL_VALES, (usuario_id,))
    total = _entero(fila[0]) if fila else 0
    if total <= 0:
        return None
    linea = f"- {_plural(total, 'vale', 'vales')} sin comprobante"
    viejo = fila[1] if fila else None
    if viejo:
        linea += f" (el más viejo, {_corta(viejo)})"
    return linea


def _bul_km(conn, usuario_id):
    """
    La regla semanal NO se reescribe aqui: se pregunta a `wa_recordatorios`,
    que es donde vive desde el recordatorio de kilometros.
    """
    import wa_bot
    import wa_recordatorios

    auto = wa_bot.auto_asignado(conn, usuario_id)
    if not auto:
        return None
    hay_lectura, _ultima = wa_recordatorios.lectura_semana(conn, auto["id"])
    if hay_lectura:
        return None

    nombre = auto.get("marca") or "tu auto"
    placas = auto.get("placas") or ""
    if placas:
        nombre = f"{nombre} ({placas})"
    return f"- falta la lectura de la semana de {nombre}"


def _bul_reportes(conn, usuario_id):
    fila = _una(conn, SQL_REPORTES, (usuario_id,))
    if not fila:
        return None
    total = _entero(fila[2])
    if total <= 0:
        return None
    folio = str(fila[0] or "").strip() or "(sin folio)"
    cliente = str(fila[1] or "").strip() or "sin cliente"
    return (f"- {_plural(total, 'reporte', 'reportes')} en borrador "
            f"(el más reciente, {folio} · {cliente})")


def _bul_tickets(conn, usuario_id):
    fila = _una(conn, SQL_TICKETS, (usuario_id,))
    total = _entero(fila[0]) if fila else 0
    if total <= 0:
        return None
    return f"- {_plural(total, 'ticket', 'tickets')} sin vale"


def _bul_cotizaciones(conn, usuario_id):
    import wa_politicas
    if not wa_politicas.puede_ver_cotizaciones(usuario_id, conn):
        return None

    corte = now_mx() - timedelta(days=COTIZACIONES_DIAS)
    nombre = ""
    try:
        fila_nombre = _una(conn, "SELECT Nombre FROM HUB_Users WHERE Id = %s",
                           (int(usuario_id),))
        nombre = str(fila_nombre[0] or "").strip() if fila_nombre else ""
    except Exception:
        nombre = ""
    fila = _una(conn, SQL_COTIZACIONES, (corte, f"%{nombre}%")) if nombre else None
    total = _entero(fila[0]) if fila else 0
    if total <= 0:
        return None

    linea = (f"- {_plural(total, 'cotización', 'cotizaciones')} "
             "sin seguimiento")
    vieja = fila[1] if fila else None
    if vieja:
        linea += f" (la más vieja, {_corta(vieja)})"
    return linea


# ─── Armado del mensaje ──────────────────────────────────────────────────────

def _recortar(encabezado, lineas):
    """Une el encabezado con las vinetas y respeta `LIMITE` con «y N mas»."""
    total = len(lineas)
    vivas = list(lineas)
    while vivas:
        quitadas = total - len(vivas)
        texto = encabezado + "\n".join(vivas)
        if quitadas:
            texto += f"\n- y {quitadas} más"
        if len(texto) <= LIMITE:
            return texto
        vivas.pop()
    return (encabezado + f"y {total} más")[:LIMITE]


def resumen(usuario_id, conn=None):
    """
    Texto con los pendientes del usuario. Nunca lanza y nunca escribe.
    """
    try:
        propio = int(usuario_id)
    except (TypeError, ValueError):
        propio = 0
    if propio <= 0:
        return SIN_PENDIENTES

    try:
        if conn is None:
            import eccsa_db
            conn = eccsa_db.get_connection()
    except Exception as exc:
        print(f"[wa_pendientes] sin conexión: {exc}")
        return MENSAJE_ERROR

    bloques = (
        ("vales", _bul_vales),
        ("kilometros", _bul_km),
        ("reportes", _bul_reportes),
        ("tickets", _bul_tickets),
        ("cotizaciones", _bul_cotizaciones),
    )

    lineas = []
    for nombre, bloque in bloques:
        try:
            linea = bloque(conn, propio)
        except Exception as exc:
            print(f"[wa_pendientes] {nombre}: {exc}")
            continue
        if linea:
            lineas.append(linea)

    if not lineas:
        return SIN_PENDIENTES
    return _recortar("Pendientes de hoy:\n", lineas)
