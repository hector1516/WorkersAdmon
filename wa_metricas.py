"""
wa_metricas.py — Métricas del bot de WhatsApp (Volt)
====================================================
Registra una fila por interacción en `HUB_BotMetricas` y arma el resumen que
pinta el panel (`/api/panel/bot/metricas`). Las preguntas en sí viven en
`HUB_BotPreguntas`; esta tabla solo lleva los contadores.

Regla de oro: **nunca lanza**. Si SQL Server no está o la migración 0076 aún
no se aplicó, `registrar()` devuelve False y `resumen()` devuelve ceros. Un
fallo de métricas no puede tumbar una respuesta del bot.

Uso:
    from wa_metricas import registrar, resumen

    registrar(id_usuario=7, modo="ia", pregunta=True, respondida=True,
              ia_ok=True, detalle="horarios")

    resumen(dias=7)
"""
import logging
from datetime import datetime, timedelta

from tz_mx import now_mx

log = logging.getLogger("wa_metricas")

DIAS_DEFECTO = 7
DIAS_MAX = 90
MAX_DETALLE = 200
MAX_MODO = 20


def _conexion(conn):
    """Devuelve la conexión a usar. La cacheada de eccsa_db NO se cierra."""
    if conn is not None:
        return conn
    import eccsa_db
    return eccsa_db.get_connection()


def _bit(valor):
    return 1 if valor else 0


def registrar(conn=None, id_usuario=None, modo="", pregunta=False,
              respondida=False, escalada=False, ia_ok=False, detalle="",
              fecha=None):
    """Inserta una métrica. Devuelve True si quedó guardada.

    Todos los argumentos son opcionales: el llamador manda los que sepa.
    `fecha` acepta datetime (por omisión, ahora en hora de México).
    """
    conexion = None
    try:
        try:
            id_usuario = int(id_usuario) if id_usuario not in (None, "") else None
        except (TypeError, ValueError):
            id_usuario = None

        fecha = fecha if isinstance(fecha, datetime) else now_mx()
        conexion = _conexion(conn)
        with conexion.cursor() as cur:
            cur.execute(
                "INSERT INTO HUB_BotMetricas "
                "(Fecha, IdUsuario, Modo, Pregunta, Respondida, Escalada, "
                " IaOk, Detalle) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (fecha, id_usuario, str(modo or "")[:MAX_MODO],
                 _bit(pregunta), _bit(respondida), _bit(escalada),
                 _bit(ia_ok), str(detalle or "")[:MAX_DETALLE]))
        conexion.commit()
        return True
    except Exception as e:
        log.warning("no se pudo registrar la métrica del bot: %s", e)
        try:
            if conexion is not None:
                conexion.rollback()
        except Exception:
            pass
        return False
    finally:
        # La conexión de eccsa_db es compartida por hilo: no se cierra aquí.
        pass


def _vacio(dias=DIAS_DEFECTO):
    """Resumen en ceros, con todos los días del rango presentes."""
    hoy = now_mx().date()
    return {
        "preguntas": 0,
        "respondidas": 0,
        "escaladas": 0,
        "ia_ok": 0,
        "ia_error": 0,
        "por_dia": [
            {"dia": (hoy - timedelta(days=i)).isoformat(), "preguntas": 0}
            for i in range(dias - 1, -1, -1)
        ],
        "por_usuario": [],
    }


def _dias_validos(dias):
    try:
        dias = int(dias)
    except (TypeError, ValueError):
        return DIAS_DEFECTO
    return max(1, min(DIAS_MAX, dias))


def resumen(dias=DIAS_DEFECTO, conn=None):
    """Resumen de los últimos `dias` (incluye hoy). Nunca lanza."""
    dias = _dias_validos(dias)
    base = _vacio(dias)
    conexion = None
    try:
        desde = datetime.combine(
            now_mx().date() - timedelta(days=dias - 1), datetime.min.time())
        conexion = _conexion(conn)

        with conexion.cursor(as_dict=True) as cur:
            cur.execute(
                "SELECT CONVERT(char(10), Fecha, 23) AS Dia, "
                "       COUNT(*) AS Total, "
                "       SUM(CASE WHEN Respondida = 1 THEN 1 ELSE 0 END) AS Respondidas, "
                "       SUM(CASE WHEN Escalada = 1 THEN 1 ELSE 0 END) AS Escaladas, "
                "       SUM(CASE WHEN IaOk = 1 THEN 1 ELSE 0 END) AS IaOk, "
                "       SUM(CASE WHEN Pregunta = 1 AND IaOk = 0 THEN 1 ELSE 0 END) AS IaError "
                "FROM HUB_BotMetricas "
                "WHERE Fecha >= %s "
                "GROUP BY CONVERT(char(10), Fecha, 23) "
                "ORDER BY Dia", (desde,))
            filas = list(cur.fetchall() or [])

        with conexion.cursor(as_dict=True) as cur:
            cur.execute(
                "SELECT TOP 10 ISNULL(u.Nombre, 'Sin usuario') AS Nombre, "
                "       COUNT(*) AS Total "
                "FROM HUB_BotMetricas m "
                "LEFT JOIN HUB_Users u ON u.Id = m.IdUsuario "
                "WHERE m.Fecha >= %s "
                "GROUP BY u.Nombre "
                "ORDER BY COUNT(*) DESC, u.Nombre", (desde,))
            usuarios = list(cur.fetchall() or [])

        por_dia = {f["Dia"]: f for f in filas}
        totales = {"preguntas": 0, "respondidas": 0, "escaladas": 0,
                   "ia_ok": 0, "ia_error": 0}
        for punto in base["por_dia"]:
            fila = por_dia.get(punto["dia"]) or {}
            punto["preguntas"] = int(fila.get("Total") or 0)
            totales["preguntas"] += punto["preguntas"]
            totales["respondidas"] += int(fila.get("Respondidas") or 0)
            totales["escaladas"] += int(fila.get("Escaladas") or 0)
            totales["ia_ok"] += int(fila.get("IaOk") or 0)
            totales["ia_error"] += int(fila.get("IaError") or 0)

        base.update(totales)
        base["por_usuario"] = [
            {"nombre": (u.get("Nombre") or "Sin usuario").strip() or "Sin usuario",
             "preguntas": int(u.get("Total") or 0)}
            for u in usuarios
        ]
        return base
    except Exception as e:
        log.warning("no se pudo leer el resumen del bot: %s", e)
        return _vacio(dias)
    finally:
        pass


__all__ = ["registrar", "resumen", "DIAS_DEFECTO", "DIAS_MAX"]
