"""
Presencia del personal por el escaneo de red
============================================

El escaner de la oficina guarda cada equipo visto en
`HUB_NetworkScanResults` (`FechaScan`). Cruzado con `HUB_NetworkDevices`
(`MACAddress`, `IdUsuario`, `Activo = 1`) y `HUB_Users` dice quien esta en la
oficina. No es un checador: es el WiFi, y solo cubre a quien tiene un
dispositivo dado de alta.

Contrato:

    presentes(conn=None, minutos=15, ahora=None) -> list[dict]
    de_usuario(usuario_id, conn=None, minutos=15, ahora=None) -> dict | None
    minutos_ventana(conn=None) -> int

- `presentes` devuelve `[{"id", "nombre", "ultima"}]` de quienes tienen un
  escaneo en los ultimos `minutos`. `minutos=None` lee `wa_presencia_min` de
  `HUB_Config` (default 15).
- `de_usuario` devuelve la ULTIMA deteccion de la persona, aunque sea vieja:
  `{"id", "nombre", "ultima", "presente"}`. Asi el bot puede decir "se le
  detecto por ultima vez a las 10:15" en vez de inventar. `None` si no tiene
  dispositivo o nunca se le ha visto.
- `ahora` permite inyectar la hora de Monterrey en las pruebas.
- `conn=None` usa `eccsa_db.get_connection()` (cacheada por hilo).

    python -m unittest tests.test_wa_presencia -v
"""
from datetime import timedelta

from tz_mx import now_mx

CLAVE_MINUTOS = "wa_presencia_min"
MINUTOS_DEFECTO = 15

SQL_CONFIG = "SELECT Valor FROM HUB_Config WHERE Clave = %s"

# La MAC se compara normalizada (mayusculas y sin espacios) porque el escaner
# la escribe tal como la ve y el inventario a mano.
_MAC_JOIN = (
    "JOIN HUB_NetworkDevices d "
    "  ON d.IdUsuario = u.Id AND d.Activo = 1 "
    "JOIN HUB_NetworkScanResults s "
    "  ON UPPER(REPLACE(LTRIM(RTRIM(s.MACAddress)), ' ', '')) = "
    "     UPPER(REPLACE(LTRIM(RTRIM(d.MACAddress)), ' ', '')) "
)

SQL_PRESENTES = (
    "SELECT u.Id, u.Nombre, MAX(s.FechaScan) AS Ultima "
    "FROM HUB_Users u "
    + _MAC_JOIN +
    "WHERE s.FechaScan >= %s "
    "GROUP BY u.Id, u.Nombre "
    "ORDER BY Ultima DESC, u.Nombre"
)

SQL_ULTIMA = (
    "SELECT TOP 1 u.Id, u.Nombre, s.FechaScan "
    "FROM HUB_Users u "
    + _MAC_JOIN +
    "WHERE u.Id = %s "
    "ORDER BY s.FechaScan DESC"
)


def _conexion(conn):
    if conn is not None:
        return conn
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
            pass        # cierre best effort: la conexion es compartida


def minutos_ventana(conn=None):
    """Ventana de presencia en minutos (`wa_presencia_min`, default 15)."""
    try:
        conn = _conexion(conn)
        cur = conn.cursor()
        try:
            cur.execute(SQL_CONFIG, (CLAVE_MINUTOS,))
            fila = cur.fetchone()
        finally:
            try:
                cur.close()
            except Exception:
                pass
        valor = int(str(fila[0]).strip()) if fila else MINUTOS_DEFECTO
    except Exception:
        return MINUTOS_DEFECTO
    return valor if valor > 0 else MINUTOS_DEFECTO


def _ahora(ahora):
    return ahora or now_mx()


def _ventana(minutos, conn):
    """
    Ventana explicita, o la de `HUB_Config` cuando llega None (o el valor por
    omision 15: si el dueno cambio `wa_presencia_min`, manda la configuracion).
    """
    if minutos is None or minutos == MINUTOS_DEFECTO:
        return minutos_ventana(conn)
    return minutos


def presentes(conn=None, minutos=15, ahora=None):
    """
    Quienes tienen un escaneo dentro de la ventana, con su ultima deteccion.

    Si la base falla, la excepcion sube: el bot contesta "no pude consultar",
    nunca "no hay nadie" (eso seria inventar).
    """
    momento = _ahora(ahora)
    ventana = _ventana(minutos, conn)
    conn = _conexion(conn)
    desde = momento - timedelta(minutes=ventana)
    filas = _filas(conn, SQL_PRESENTES, (desde,))

    resultado = []
    for fila in filas:
        try:
            resultado.append({"id": int(fila[0]),
                              "nombre": str(fila[1] or "").strip(),
                              "ultima": fila[2]})
        except (TypeError, ValueError, IndexError):
            continue
    return resultado


def de_usuario(usuario_id, conn=None, minutos=15, ahora=None):
    """
    Ultima deteccion de una persona, dentro o fuera de la ventana.
    `None` si no tiene dispositivo activo o nunca se le ha visto. Un fallo de
    base sube como excepcion: "no hay registro" solo se dice con datos.
    """
    try:
        propio = int(usuario_id)
    except (TypeError, ValueError):
        return None
    if propio <= 0:
        return None

    momento = _ahora(ahora)
    ventana = _ventana(minutos, conn)
    conn = _conexion(conn)
    filas = _filas(conn, SQL_ULTIMA, (propio,))
    if not filas:
        return None

    fila = filas[0]
    try:
        ultima = fila[2]
        return {"id": int(fila[0]),
                "nombre": str(fila[1] or "").strip(),
                "ultima": ultima,
                "presente": bool(ultima and ultima >= momento -
                                 timedelta(minutes=ventana))}
    except (TypeError, ValueError, IndexError):
        return None
