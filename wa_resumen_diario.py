"""
Resumen diario por WhatsApp
===========================

Cada día, a la hora configurada, manda **un** mensaje corto con lo que pasó y
lo que quedó pendiente:

  - vales solicitados, generados y pendientes de comprobante;
  - tickets OxxoGas sin vale;
  - reportes de servicio sin firmar;
  - kilómetros de la semana sin registrar;
  - llegadas tarde de hoy.

Reglas:

- Solo a los teléfonos de `wa_resumen_telefonos` (separados por comas). Sin
  teléfonos **no manda nada** y lo deja en el log: no se adivina un destino.
- Una vez al día: la fecha del último envío queda en `HUB_Config`
  (`wa_resumen_ultimo`). Si el worker se reinicia a las 19:00, no repite.
- Respeta `canales.activo('whatsapp')`; con el canal apagado no manda ni marca
  el día, así que al prenderlo sale el resumen de ese día.
- `wa_resumen_activo = 0` lo deja latiendo sin mandar.
- Sin emojis. Texto corto con enlaces profundos (`wa_links`).

Configuración (`HUB_Config`):

    wa_resumen_activo     1
    wa_resumen_hora       18:30
    wa_resumen_telefonos  5218123211516, 5215512345678

Contrato:

    ciclo(ahora=None, conn=None, enviar=None, cfg=None) -> (detalle, enviados)

- `ahora`: datetime naive en hora de México; en producción `tz_mx.now_mx()`.
- `enviar`: `callable(chat_id, texto) -> (ok, detalle)`; por omisión,
  `openwa_client.enviar_texto`. Nunca lanza hacia el ciclo.
- Los fallos de envío se registran y no marcan el día: el siguiente ciclo
  reintenta.

    python -m unittest tests.test_wa_resumen_diario -v
"""
import os
import time
from datetime import datetime, timedelta

from tz_mx import now_mx

import wa_links

WORKER = "wa_resumen_diario"

# Revisar cada 5 min basta: la hora es un umbral, no una ventana de segundos.
WA_RESUMEN_CICLO_SEG = max(
    60, int(os.environ.get("WA_RESUMEN_CICLO_SEG") or 300))

HORA_DEFECTO = "18:30"

MESES = ("ene", "feb", "mar", "abr", "may", "jun",
         "jul", "ago", "sep", "oct", "nov", "dic")

CLAVES_CONFIG = (
    "wa_resumen_activo",
    "wa_resumen_hora",
    "wa_resumen_telefonos",
    "wa_resumen_ultimo",
)

DEFAULTS = {"activo": True, "hora": HORA_DEFECTO, "telefonos": ""}

# ── SQL (todo con %s: pymssql/DB-Lib no soporta `?`) ─────────────────────────

SQL_CONFIG = (
    "SELECT Clave, CAST(Valor AS VARCHAR(200)) FROM HUB_Config "
    "WHERE Clave IN (%s, %s, %s, %s)"
)

SQL_VALES_HOY = (
    "SELECT COUNT(*), "
    "       SUM(CASE WHEN Estatus = 'GENERADO' THEN 1 ELSE 0 END), "
    "       SUM(CASE WHEN Estatus IN ('PENDIENTE', 'APROBADO') THEN 1 ELSE 0 END) "
    "FROM HUB_SolicitudVales "
    "WHERE FechaSolicitud >= %s AND FechaSolicitud < %s"
)

SQL_VALES_PENDIENTES = (
    "SELECT COUNT(*) FROM HUB_SolicitudVales v "
    "WHERE v.Estatus = 'GENERADO' "
    "  AND NOT EXISTS (SELECT 1 FROM HUB_OxxoGasTickets t "
    "                  WHERE t.IdSolicitudVale = v.Id)"
)

SQL_TICKETS_SIN_VALE = (
    "SELECT COUNT(*) FROM HUB_OxxoGasTickets WHERE IdSolicitudVale IS NULL"
)

SQL_REPORTES_SIN_FIRMA = (
    "SELECT COUNT(*) FROM ReportesServicio "
    "WHERE ISNULL(Eliminado, 0) = 0 AND Estatus <> 'Firmado'"
)

SQL_KM_SIN_REGISTRAR = (
    "SELECT COUNT(*) FROM HUB_Automoviles a "
    "WHERE a.IdUsuarioAsignado IS NOT NULL "
    "  AND NOT EXISTS (SELECT 1 FROM HUB_RegistroKilometros k "
    "                  WHERE k.IdAutomovil = a.Id AND k.FechaHora >= %s)"
)

SQL_LLEGADAS_TARDE = (
    "SELECT COUNT(*) FROM HUB_AsistenciaDiaria "
    "WHERE Fecha = %s AND ISNULL(EntradaTardia, 0) = 1"
)

SQL_MERGE_ULTIMO = (
    "MERGE HUB_Config AS target "
    "USING (SELECT %s AS Clave) AS source "
    "ON target.Clave = source.Clave "
    "WHEN MATCHED THEN "
    "    UPDATE SET Valor = %s, Actualizado = GETDATE() "
    "WHEN NOT MATCHED THEN "
    "    INSERT (Clave, Valor) VALUES (%s, %s);"
)


# ── Utilidades ───────────────────────────────────────────────────────────────

def _log(mensaje):
    print(f"[{WORKER} {time.strftime('%Y-%m-%d %H:%M:%S')}] {mensaje}", flush=True)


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


def _entero(valor):
    try:
        return int(valor or 0)
    except (TypeError, ValueError):
        return 0


def _flag(valor, defecto):
    if valor is None:
        return defecto
    return str(valor).strip().lower() not in ("0", "", "false", "no", "off")


def _hora(valor, defecto=HORA_DEFECTO):
    """'18:30' → (18, 30). Acepta '18' y tolera espacios."""
    texto = str(valor if valor is not None else "").strip() or defecto
    for formato in ("%H:%M", "%H"):
        try:
            momento = datetime.strptime(texto, formato)
            return momento.hour, momento.minute
        except ValueError:
            continue
    momento = datetime.strptime(defecto, "%H:%M")
    return momento.hour, momento.minute


def _plural(total, singular, plural):
    return f"{total} {singular if total == 1 else plural}"


# ── Configuración ────────────────────────────────────────────────────────────

def leer_config(conn):
    """Valores de `HUB_Config` con omisiones. Nunca lanza."""
    valores = {}
    try:
        for fila in _filas(conn, SQL_CONFIG, CLAVES_CONFIG):
            valores[str(fila[0])] = str(fila[1] if fila[1] is not None else "").strip()
    except Exception as exc:
        _log(f"no se pudo leer HUB_Config: {exc}")

    return {
        "activo": _flag(valores.get("wa_resumen_activo"), DEFAULTS["activo"]),
        "hora": valores.get("wa_resumen_hora") or DEFAULTS["hora"],
        "telefonos": valores.get("wa_resumen_telefonos") or DEFAULTS["telefonos"],
        "ultimo": valores.get("wa_resumen_ultimo") or "",
    }


def telefonos(cfg):
    """chatIds de los teléfonos configurados (lista vacía si no hay)."""
    from openwa_client import normalizar_chat_ids
    validos, rechazados = normalizar_chat_ids(cfg.get("telefonos"))
    if rechazados:
        _log(f"teléfonos rechazados: {', '.join(rechazados)}")
    return validos


# ── Datos ────────────────────────────────────────────────────────────────────

def datos(conn, ahora):
    """Conteos del resumen. Cada bloque falla por separado."""
    manana = datetime(ahora.year, ahora.month, ahora.day) + timedelta(days=1)
    desde = datetime(ahora.year, ahora.month, ahora.day)
    lunes = desde - timedelta(days=desde.weekday())

    salida = {"vales": 0, "generados": 0, "aprobados": 0,
              "vales_pendientes": 0, "tickets": 0, "reportes": 0,
              "km": 0, "tarde": 0}

    bloques = (
        ("vales", SQL_VALES_HOY, (desde, manana)),
        ("vales_pendientes", SQL_VALES_PENDIENTES, ()),
        ("tickets", SQL_TICKETS_SIN_VALE, ()),
        ("reportes", SQL_REPORTES_SIN_FIRMA, ()),
        ("km", SQL_KM_SIN_REGISTRAR, (lunes,)),
        ("tarde", SQL_LLEGADAS_TARDE, (ahora.date(),)),
    )
    for nombre, sql, params in bloques:
        try:
            fila = _una(conn, sql, params)
        except Exception as exc:
            _log(f"{nombre}: {exc}")
            continue
        if not fila:
            continue
        if nombre == "vales":
            salida["vales"] = _entero(fila[0])
            salida["generados"] = _entero(fila[1])
            salida["aprobados"] = _entero(fila[2])
        else:
            salida[nombre] = _entero(fila[0])
    return salida


def texto(datos_resumen, ahora):
    """Mensaje corto, sin emojis, con enlaces profundos."""
    d = datos_resumen
    lineas = [
        f"Resumen del {ahora.day} {MESES[ahora.month - 1]} {ahora.year}",
        f"- Vales: {_plural(d['vales'], 'solicitado', 'solicitados')}, "
        f"{_plural(d['generados'], 'generado', 'generados')}, "
        f"{d['vales_pendientes']} pendientes de comprobante",
        f"- Tickets sin vale: {d['tickets']}",
        f"- Reportes sin firmar: {d['reportes']}",
        f"- Kilómetros de la semana sin registrar: {d['km']}",
        f"- Llegadas tarde: {d['tarde']}",
        "",
        f"Vales: {wa_links.vale()}",
        f"Reportes: {wa_links.reporte('')}",
        f"Kilómetros: {wa_links.kilometros()}",
    ]
    return "\n".join(lineas)


# ── Envío ────────────────────────────────────────────────────────────────────

def _marcar_enviado(conn, ahora):
    """Guarda la fecha del envío. Nunca lanza: no puede tumbar el ciclo."""
    try:
        cur = conn.cursor()
        try:
            dia = ahora.date().isoformat()
            cur.execute(SQL_MERGE_ULTIMO,
                        ("wa_resumen_ultimo", dia, "wa_resumen_ultimo", dia))
            conn.commit()
        finally:
            try:
                cur.close()
            except Exception:
                pass
        return True
    except Exception as exc:
        _log(f"no se pudo guardar wa_resumen_ultimo: {exc}")
        return False


def _enviar_seguro(enviar, chat, texto_mensaje):
    try:
        ok, detalle = enviar(chat, texto_mensaje)
        return bool(ok), str(detalle or "")
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def ciclo(ahora=None, conn=None, enviar=None, cfg=None):
    """
    Un turno. Devuelve `(detalle, enviados)` para el log y el heartbeat.
    No lanza por un fallo de OpenWA ni de una consulta.
    """
    ahora = ahora or now_mx()

    propio = conn is None
    if propio:
        import eccsa_db
        conn = eccsa_db.get_connection()
    if enviar is None:
        import openwa_client
        enviar = openwa_client.enviar_texto

    try:
        cfg = cfg or leer_config(conn)
        if not cfg["activo"]:
            return "resumen apagado", 0

        destinos = telefonos(cfg)
        if not destinos:
            _log("sin teléfonos en wa_resumen_telefonos: no se manda nada")
            return "sin teléfonos configurados", 0

        if str(cfg.get("ultimo") or "").strip() == ahora.date().isoformat():
            return "ya se mandó hoy", 0

        hora, minuto = _hora(cfg.get("hora"))
        if (ahora.hour, ahora.minute) < (hora, minuto):
            return "antes de la hora", 0

        try:
            import canales
            if not canales.activo("whatsapp"):
                return "canal whatsapp apagado", 0
        except Exception:
            pass        # si no se puede saber, se intenta (mismo criterio que canales)

        texto_mensaje = texto(datos(conn, ahora), ahora)

        enviados, fallos = 0, []
        for chat in destinos:
            ok, detalle = _enviar_seguro(enviar, chat, texto_mensaje)
            if ok:
                enviados += 1
            else:
                fallos.append(f"{chat}: {detalle}")

        if fallos:
            _log("no se pudo enviar a " + "; ".join(fallos))

        if not enviados:
            return "no se pudo enviar a ningún teléfono", 0

        _marcar_enviado(conn, ahora)
        detalle = f"resumen enviado a {_plural(enviados, 'teléfono', 'teléfonos')}"
        if fallos:
            detalle += f" ({len(fallos)} fallo(s))"
        return detalle, enviados
    finally:
        if propio:
            try:
                conn.close()
            except Exception:
                pass


def main():
    try:
        from worker_heartbeat import heartbeat
    except Exception:
        def heartbeat(worker, detail="", count=None):
            return False

    _log(f"resumen diario iniciado (ciclo={WA_RESUMEN_CICLO_SEG}s)")
    while True:
        detalle, enviados = "error", 0
        try:
            detalle, enviados = ciclo()
            if enviados:
                _log(detalle)
        except Exception as exc:
            detalle = f"ERROR: {exc}"[:300]
            _log(f"error en el ciclo (se sigue): {exc}")
            import traceback
            traceback.print_exc()
        try:
            heartbeat(WORKER, detail=detalle, count=enviados)
        except Exception:
            pass
        time.sleep(WA_RESUMEN_CICLO_SEG)


if __name__ == "__main__":
    main()
