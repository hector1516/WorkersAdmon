"""
Recordatorios proactivos del bot de WhatsApp (fase C)
======================================================

El bot ya contesta lo que le preguntan (`wa_bot`, `wa_consultas`). Esto es el
otro sentido: lo que el bot dice **sin que se lo pregunten**, porque falta un
dato que solo el usuario tiene.

Todos los pendientes de una persona van en **un solo mensaje al día**. No se
manda nada fuera del horario de oficina (lunes a viernes 08:30-18:30 a partir
de 2027, antes 09:00-18:30; sábados y domingos descanso), ni a quien no tiene
WhatsApp registrado, y nunca se repite el mismo aviso más de lo que dice
`HUB_Config`.

  1. **KM**: los kilómetros son **semanales**. Si el auto asignado no tiene
     lectura desde el lunes a las 00:00, se le recuerda a su conductor **una vez
     por semana** hasta que la registre.
  2. **VALE**: un vale GENERADO lleva más de `wa_rec_vale_horas` horas sin el
     comprobante (`HUB_OxxoGasTickets`). Se avisa a quien lo solicitó, en un
     solo mensaje con todos sus vales pendientes, **una vez por evento** y como
     máximo `wa_rec_vale_max` veces por persona. Un vale con más de
     `govale_recordatorio_dias_max` días (default 15) ya no se recuerda: es la
     misma regla de `cron_vales_recordatorios`, y son tickets que no se van a
     subir, así que insistir solo molesta.
     Con `wa_rec_vale_individual` encendido se incluye el detalle con folio,
     monto, fecha y el enlace de cada vale, pero **todo va en el mismo mensaje**
     consolidado con los demás pendientes.
  3. **REPORTE**: reportes sin firma, agrupados por técnico en ese mismo mensaje.
  4. **GUARDIA**: un día antes, un solo mensaje directo al ingeniero de guardia.

El resumen del lunes ya no sale como aviso aparte: vive en el resumen diario
de las 18:30 (`wa_resumen_diario`).

## Dedupe

`HUB_WaRecordatorios` (migración `0067_wa_recordatorios.sql`) guarda cada
intento con su `(Tipo, Clave, IdUsuario, FechaDia)`. La clave del índice único
es justamente eso: no se puede mandar dos veces el mismo aviso el mismo día.
Los **fallos también se registran** (`Ok = 0`): si OpenWA está caído, el ciclo
siguiente no vuelve a intentarlo en bucle; el aviso se reintenta cuando la
ventana de repetición lo permita (o al día siguiente, con la clave de ese día).

El tope diario (`wa_rec_max_dia`, 3 por omisión) se cuenta sobre lo **enviado**
(`Ok = 1`) del día, para que un fallo de OpenWA no le gaste el presupuesto al
usuario.

## Contrato

    ciclo(ahora=None, conn=None, enviar=None, cfg=None) -> (detalle, enviados)

- `ahora`: datetime naive en hora de México. En producción se omite y se usa
  `tz_mx.now_mx()`; las pruebas lo pasan para fijar la hora.
- `conn`: conexión de BD. Si es None se abre con `eccsa_db.get_connection()` y
  se cierra al terminar.
- `enviar`: `callable(chat_id, texto) -> (ok, detalle)`. Por omisión,
  `openwa_client.enviar_texto`. **Nunca lanza**: un fallo de OpenWA se registra
  con `Ok = 0` y el ciclo sigue.
- `cfg`: diccionario ya leído de `HUB_Config`. Si es None se lee.

Este módulo no importa SQL Server al cargarse de forma dura: `eccsa_db` se
importa dentro de `ciclo`, así que las pruebas no necesitan la base.

    python -m py_compile wa_recordatorios.py
    python -m unittest tests.test_wa_recordatorios -v
"""
import os
import time
from datetime import date, datetime, timedelta

from tz_mx import now_mx

WORKER = "wa_recordatorios"

# Cada cuánto se da un turno. Quince minutos: la ventana es de horas, así que no
# hace falta más frecuencia, y un ciclo corto solo multiplicaría las consultas.
WA_REC_CICLO_SEG = max(60, int(os.environ.get("WA_REC_CICLO_SEG") or 900))

# Ventana de envío: lunes a viernes, 09:00 a 18:30 (hora de México).
HORA_INICIO = 9
MINUTO_INICIO = 0
HORA_FIN = 18
MINUTO_FIN = 30

# El resumen del lunes solo sale en su media hora.
RESUMEN_DESDE = 9 * 60
RESUMEN_HASTA = 9 * 60 + 30

# Un auto no se recuerda más de una vez cada 3 días.
DEDUPE_KM_DIAS = 3

MESES = ("ene", "feb", "mar", "abr", "may", "jun",
         "jul", "ago", "sep", "oct", "nov", "dic")

CLAVES_CONFIG = (
    "wa_rec_activo",
    "wa_rec_km_dias",
    "wa_rec_vale_horas",
    "wa_rec_vale_max",
    "wa_rec_vale_individual",
    "wa_rec_max_dia",
    "govale_recordatorio_dias_max",
    "wa_rec_reporte",
    "wa_rec_reporte_dias",
)

DEFAULTS = {
    "activo": True,
    "km_dias": 3,
    "vale_horas": 48,
    "vale_max": 3,
    "vale_individual": False,
    "max_dia": 1,
    "vale_dias_max": 15,
    "reporte": True,
    "reporte_dias": 3,
}

# A dónde se sube el comprobante. Es la misma página de Field que usa la app.
ENLACE_VALES = "https://field.ecc-sa.com.mx/vales"

# ── SQL ──────────────────────────────────────────────────────────────────────
# Todo con `%s` (pymssql/DB-Lib no soporta `?`).

SQL_CONFIG = (
    "SELECT Clave, CAST(Valor AS VARCHAR(200)) FROM HUB_Config "
    "WHERE Clave IN (" + ", ".join(["%s"] * len(CLAVES_CONFIG)) + ")"
)

SQL_CONTEO_DIA = (
    "SELECT IdUsuario, COUNT(*) FROM HUB_WaRecordatorios "
    "WHERE FechaDia = %s AND Ok = 1 AND Tipo <> 'VOLT' GROUP BY IdUsuario"
)

SQL_YA_HOY = (
    "SELECT COUNT(*) FROM HUB_WaRecordatorios "
    "WHERE Tipo = %s AND Clave = %s AND IdUsuario = %s AND FechaDia = %s"
)

SQL_YA_EVENTO = (
    "SELECT COUNT(*) FROM HUB_WaRecordatorios "
    "WHERE Tipo = %s AND Clave = %s AND IdUsuario = %s AND Ok = 1"
)

SQL_KM_DEDUPE = (
    "SELECT COUNT(*) FROM HUB_WaRecordatorios "
    "WHERE Tipo = 'KM' AND Clave = %s AND IdUsuario = %s AND FechaDia >= %s"
)

SQL_VALE_HIST = (
    "SELECT COUNT(*) FROM HUB_WaRecordatorios "
    "WHERE Tipo = 'VALE' AND Clave = %s AND IdUsuario = %s AND Ok = 1"
)

SQL_INSERT = (
    "INSERT INTO HUB_WaRecordatorios "
    "(Tipo, Clave, IdUsuario, FechaDia, Enviado, Ok, Detalle) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s)"
)

# Autos con conductor y WhatsApp. El `IS NULL` y el `<> ''` son redundantes a
# propósito: si el conductor está asignado pero sin número, no hay a quién
# avisar y el auto no entra al universo.
SQL_UNIVERSO_KM = (
    "SELECT a.Id, a.MarcaModelo, a.Placas, a.IdUsuarioAsignado, "
    "       u.Nombre, w.Telefono "
    "FROM HUB_Automoviles a "
    "JOIN HUB_Users u ON u.Id = a.IdUsuarioAsignado "
    "JOIN HUB_UsuariosWhatsapp w "
    "  ON w.IdUsuario = a.IdUsuarioAsignado AND w.Activo = 1 "
    "WHERE a.IdUsuarioAsignado IS NOT NULL "
    "  AND LTRIM(RTRIM(ISNULL(w.Telefono, ''))) <> '' "
    "ORDER BY a.Id"
)

# Última lectura del auto (haya la fecha que haya) y cuántas lecturas caen
# dentro de la ventana. Si no hay ninguna fila, el auto nunca se ha leído.
SQL_KM_AUTO = (
    "SELECT TOP 1 k.Kilometros, k.FechaHora, "
    "       (SELECT COUNT(*) FROM HUB_RegistroKilometros k2 "
    "         WHERE k2.IdAutomovil = k.IdAutomovil AND k2.FechaHora >= %s) "
    "         AS Recientes "
    "FROM HUB_RegistroKilometros k "
    "WHERE k.IdAutomovil = %s "
    "ORDER BY k.FechaHora DESC, k.Id DESC"
)

SQL_VALES = (
    "SELECT v.Id, v.IdSolicitante, v.MontoUnit, v.FechaSolicitud, "
    "       u.Nombre, w.Telefono "
    "FROM HUB_SolicitudVales v "
    "JOIN HUB_Users u ON u.Id = v.IdSolicitante "
    "JOIN HUB_UsuariosWhatsapp w "
    "  ON w.IdUsuario = v.IdSolicitante AND w.Activo = 1 "
    "WHERE v.Estatus = 'GENERADO' "
    "  AND v.FechaSolicitud <= %s "
    "  AND v.FechaSolicitud >= %s "
    "  AND NOT EXISTS (SELECT 1 FROM HUB_OxxoGasTickets t "
    "                  WHERE t.IdSolicitudVale = v.Id) "
    "  AND LTRIM(RTRIM(ISNULL(w.Telefono, ''))) <> '' "
    "ORDER BY v.FechaSolicitud, v.Id"
)

SQL_USUARIOS_WA = (
    "SELECT w.IdUsuario, u.Nombre, w.Telefono "
    "FROM HUB_UsuariosWhatsapp w "
    "JOIN HUB_Users u ON u.Id = w.IdUsuario "
    "WHERE w.Activo = 1 "
    "  AND LTRIM(RTRIM(ISNULL(w.Telefono, ''))) <> '' "
    "ORDER BY w.IdUsuario"
)

SQL_KM_MES = (
    "SELECT COUNT(*) FROM HUB_RegistroKilometros "
    "WHERE IdUsuario = %s AND FechaHora >= %s"
)

SQL_REPORTES_SIN_FIRMA = (
    "SELECT r.IdReporte, r.Folio, r.Cliente, r.Tecnico, r.Fecha, "
    "       DATEDIFF(DAY, r.Fecha, GETDATE()) AS Dias, "
    "       u.Id, w.Telefono "
    "FROM ReportesServicio r "
    "JOIN HUB_Users u "
    "  ON LTRIM(RTRIM(u.Nombre)) = LTRIM(RTRIM(r.Tecnico)) AND u.Activo = 1 "
    "JOIN HUB_UsuariosWhatsapp w ON w.IdUsuario = u.Id AND w.Activo = 1 "
    "WHERE (r.FirmaConformidad IS NULL OR DATALENGTH(r.FirmaConformidad) = 0) "
    "  AND ISNULL(r.Eliminado, 0) = 0 "
    "  AND DATEDIFF(DAY, r.Fecha, GETDATE()) >= %s "
    "ORDER BY r.Fecha ASC, r.IdReporte ASC"
)

SQL_GUARDIAS_PROXIMAS = (
    "SELECT g.Id, g.FechaInicio, g.FechaFin, g.IdUsuario, g.Tipo, g.Notas, "
    "       u.Nombre, w.Telefono "
    "FROM HUB_Guardias g "
    "JOIN HUB_Users u ON u.Id = g.IdUsuario AND u.Activo = 1 "
    "LEFT JOIN HUB_UsuariosWhatsapp w ON w.IdUsuario = u.Id AND w.Activo = 1 "
    "WHERE g.FechaInicio >= GETDATE() "
    "  AND g.FechaInicio <= DATEADD(day, 7, GETDATE()) "
    "ORDER BY g.FechaInicio ASC"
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


def _ent(valor, defecto, minimo=1):
    try:
        return max(minimo, int(str(valor).strip()))
    except (TypeError, ValueError):
        return defecto


def _flag(valor, defecto):
    if valor is None:
        return defecto
    return str(valor).strip().lower() not in ("0", "", "false", "no", "off")


def _fecha(valor):
    """Fecha corta en español: «26 nov 2026»."""
    momento = valor
    if isinstance(valor, date) and not isinstance(valor, datetime):
        momento = datetime(valor.year, valor.month, valor.day)
    if not isinstance(momento, datetime):
        texto = str(valor or "").strip()
        momento = None
        for formato in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d/%m/%Y"):
            try:
                momento = datetime.strptime(texto[:19], formato)
                break
            except ValueError:
                continue
    if momento is None:
        return "sin fecha"
    return f"{momento.day} {MESES[momento.month - 1]} {momento.year}"


def _dinero(valor):
    try:
        return f"${float(valor or 0):,.2f}"
    except (TypeError, ValueError):
        return "$0.00"


def _chat(telefono):
    """chatId de WhatsApp para el número registrado (o None si no sirve)."""
    try:
        from openwa_client import normalizar_chat_id
        return normalizar_chat_id(telefono)
    except Exception:
        return None


def _texto(valor, limite=200):
    txt = " ".join(str(valor or "").split())
    return txt[:limite]


# ── Ventana de envío ─────────────────────────────────────────────────────────

def en_ventana(ahora):
    """L-V 08:30-18:30 a partir de 2027; antes 09:00-18:30. Fin de semana no se manda nada."""
    if ahora.weekday() > 4:
        return False
    inicio = HORA_INICIO * 60 + MINUTO_INICIO
    if ahora.date() >= date(2027, 1, 1):
        inicio = 8 * 60 + 30
    minutos = ahora.hour * 60 + ahora.minute
    return inicio <= minutos <= HORA_FIN * 60 + MINUTO_FIN


# ── Configuración ────────────────────────────────────────────────────────────

def leer_config(conn):
    """
    Valores de `HUB_Config` con sus omisiones. Si la consulta falla se usan los
    de fábrica: es mejor un recordatorio con la regla por omisión que ninguno.
    """
    valores = {}
    try:
        for fila in _filas(conn, SQL_CONFIG, CLAVES_CONFIG):
            valores[str(fila[0])] = str(fila[1] if fila[1] is not None else "").strip()
    except Exception as exc:
        print(f"[{WORKER}] no se pudo leer HUB_Config: {exc}")

    return {
        "activo": _flag(valores.get("wa_rec_activo"), DEFAULTS["activo"]),
        "km_dias": _ent(valores.get("wa_rec_km_dias"), DEFAULTS["km_dias"]),
        "vale_horas": _ent(valores.get("wa_rec_vale_horas"), DEFAULTS["vale_horas"]),
        "vale_max": _ent(valores.get("wa_rec_vale_max"), DEFAULTS["vale_max"]),
        "vale_individual": _flag(valores.get("wa_rec_vale_individual"),
                                 DEFAULTS["vale_individual"]),
        "max_dia": _ent(valores.get("wa_rec_max_dia"), DEFAULTS["max_dia"]),
        "vale_dias_max": _ent(valores.get("govale_recordatorio_dias_max"),
                              DEFAULTS["vale_dias_max"]),
        "reporte": _flag(valores.get("wa_rec_reporte"),
                         DEFAULTS["reporte"]),
        "reporte_dias": _ent(valores.get("wa_rec_reporte_dias"),
                             DEFAULTS["reporte_dias"]),
    }


# ── Dedupe ───────────────────────────────────────────────────────────────────

def _contar_hoy(conn, hoy):
    """Mensajes realmente enviados hoy, por usuario."""
    conteo = {}
    for fila in _filas(conn, SQL_CONTEO_DIA, (hoy,)):
        try:
            conteo[int(fila[0])] = int(fila[1] or 0)
        except (TypeError, ValueError):
            continue
    return conteo


def _ya_hoy(conn, tipo, clave, usuario_id, hoy):
    fila = _una(conn, SQL_YA_HOY, (tipo, clave, usuario_id, hoy))
    try:
        return bool(fila and int(fila[0] or 0))
    except (TypeError, ValueError):
        return False


def _ya_evento(conn, tipo, clave, usuario_id):
    """¿Este evento ya se avisó alguna vez? El texto puede cambiar; la clave no."""
    fila = _una(conn, SQL_YA_EVENTO, (tipo, clave, usuario_id))
    try:
        return bool(fila and int(fila[0] or 0))
    except (TypeError, ValueError):
        return False


def _km_reciente(conn, clave, usuario_id, hoy):
    """¿Ya se le recordó este auto hoy? Es un aviso al día, no cada 3 días."""
    fila = _una(conn, SQL_KM_DEDUPE, (clave, usuario_id, hoy))
    try:
        return bool(fila and int(fila[0] or 0))
    except (TypeError, ValueError):
        return False


def _vale_historial(conn, clave, usuario_id):
    """Avisos de vales que YA salieron a esta persona (los fallos no gastan cupo)."""
    fila = _una(conn, SQL_VALE_HIST, (clave, usuario_id))
    try:
        return int(fila[0] or 0) if fila else 0
    except (TypeError, ValueError):
        return 0


def _marcar_enviado(conn, candidato, ahora):
    """Pasa el intento (Ok=0) a enviado. Nunca lanza."""
    try:
        cur = conn.cursor()
        try:
            cur.execute(
                "UPDATE HUB_WaRecordatorios SET Ok = 1, Enviado = GETDATE() "
                "WHERE Tipo = %s AND Clave = %s AND IdUsuario = %s AND FechaDia = %s",
                (candidato["tipo"], candidato["clave"],
                 candidato["usuario_id"], ahora.date()))
            conn.commit()
        finally:
            try:
                cur.close()
            except Exception:
                pass
    except Exception:
        pass


def _marcar_fallo(conn, candidato, ahora, detalle):
    """Deja el motivo del fallo en la fila del intento. Nunca lanza."""
    try:
        cur = conn.cursor()
        try:
            cur.execute(
                "UPDATE HUB_WaRecordatorios SET Ok = 0, Detalle = %s "
                "WHERE Tipo = %s AND Clave = %s AND IdUsuario = %s AND FechaDia = %s",
                (_texto(f"{candidato['motivo']}: {detalle}"),
                 candidato["tipo"], candidato["clave"],
                 candidato["usuario_id"], ahora.date()))
            conn.commit()
        finally:
            try:
                cur.close()
            except Exception:
                pass
    except Exception:
        pass


def _registrar(conn, candidato, ahora, ok, detalle):
    """Guarda el intento. Un fallo de OpenWA queda como Ok=0 y no se reintenta hoy."""
    try:
        cur = conn.cursor()
        try:
            cur.execute(SQL_INSERT, (
                candidato["tipo"], candidato["clave"], candidato["usuario_id"],
                ahora.date(), ahora, 1 if ok else 0,
                _texto(f"{candidato['motivo']}: {detalle}" if detalle else candidato["motivo"]),
            ))
            conn.commit()
        finally:
            try:
                cur.close()
            except Exception:
                pass
        return True
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        print(f"[{WORKER}] no se pudo registrar {candidato['tipo']} "
              f"{candidato['clave']}: {exc}")
        return False


# ── Candidatos ───────────────────────────────────────────────────────────────

def desde_lunes(ahora=None):
    """Lunes a las 00:00 de la semana en curso (hora de México)."""
    ahora = ahora or now_mx()
    lunes = ahora - timedelta(days=ahora.weekday())
    return lunes.replace(hour=0, minute=0, second=0, microsecond=0)


def lectura_semana(conn, auto_id, ahora=None):
    """
    `(hay_lectura, ultima_fecha)` del auto en la semana en curso.

    La regla de los kilómetros es **semanal** y vive aquí: si hay al menos una
    lectura desde el lunes a las 00:00, no falta nada. `ultima_fecha` es la
    última lectura registrada (de cualquier fecha), para el texto del aviso.
    La usan los recordatorios y el resumen de pendientes del bot.
    """
    desde = desde_lunes(ahora)
    lectura = _una(conn, SQL_KM_AUTO, (desde, auto_id))
    if not lectura:
        return False, None
    try:
        recientes = int(lectura[2] or 0)
    except (TypeError, ValueError, IndexError):
        recientes = 0
    return bool(recientes), lectura[1]


def _candidatos_km(conn, cfg, ahora):
    """
    Autos asignados sin lectura **esta semana**, con el texto ya armado.

    Los kilómetros se registran una vez por semana: si ya hay lectura desde el
    lunes a las 00:00, no se pide nada. Si no, se recuerda una vez al día hasta
    que la persona la mande.
    """
    salida = []
    for fila in _filas(conn, SQL_UNIVERSO_KM, ()):
        try:
            auto_id, marca, placas, usuario_id, nombre, telefono = fila[:6]
            auto_id, usuario_id = int(auto_id), int(usuario_id)
        except (TypeError, ValueError):
            continue

        hay_lectura, ultima = lectura_semana(conn, auto_id, ahora)
        if hay_lectura:
            continue            # ya hay lectura de esta semana: nada que pedir
        if ultima is not None:
            texto = (f"Hola {str(nombre or '').strip()}, no veo kilómetros de "
                     f"{str(marca or '').strip()} ({str(placas or '').strip()}) "
                     f"esta semana; la última lectura fue el {_fecha(ultima)}. "
                     "¿Me pasas el odómetro?")
        else:
            texto = (f"Hola {str(nombre or '').strip()}, no tienes lecturas "
                     f"registradas de {str(marca or '').strip()} "
                     f"({str(placas or '').strip()}). "
                     "¿Me pasas la lectura del odómetro?")

        # Una sola notificación por episodio pendiente: si sigue sin registrar
        # lectura, no se repite la semana siguiente. Cuando registra una
        # lectura nueva y luego vuelve a faltar otra semana, la clave cambia y
        # se avisa una vez más.
        ultima_txt = (ultima.strftime("%Y-%m-%d")
                      if hasattr(ultima, "strftime") else str(ultima or "nunca"))
        salida.append({
            "tipo": "KM",
            "clave": f"{auto_id}:{ultima_txt}",
            "usuario_id": usuario_id,
            "telefono": telefono,
            "nombre": str(nombre or "").strip(),
            "texto": texto,
            "motivo": f"km auto {auto_id}",
        })
    return salida


def _vales_pendientes(conn, cfg, ahora):
    """
    Vales GENERADO sin comprobante, dentro de la gracia y del tope de edad.

    Devuelve `{usuario_id: [(id, monto, fecha, nombre, telefono), ...]}`. Lo
    comparten el aviso agrupado y el individual para que la regla sea la misma.
    """
    corte = ahora - timedelta(hours=cfg["vale_horas"])
    corte_viejo = ahora - timedelta(days=cfg["vale_dias_max"])
    por_usuario = {}
    for fila in _filas(conn, SQL_VALES, (corte, corte_viejo)):
        try:
            vale_id, usuario_id = int(fila[0]), int(fila[1])
        except (TypeError, ValueError):
            continue
        por_usuario.setdefault(usuario_id, []).append(
            (vale_id, fila[2], fila[3], str(fila[4] or "").strip(), fila[5]))
    return por_usuario


def _candidatos_vales(conn, cfg, ahora):
    """
    Vales GENERADO sin comprobante, pasadas las horas de gracia y dentro del
    tope de edad (`govale_recordatorio_dias_max`, default 15 días).

    Se agrupan **por persona**: un solo mensaje con sus vales pendientes. Antes
    salía uno por vale y quien tenía cuatro recibía cuatro mensajes seguidos.
    """
    por_usuario = _vales_pendientes(conn, cfg, ahora)
    salida = []
    for usuario_id, vales in por_usuario.items():
        nombre, telefono = vales[0][3], vales[0][4]
        lineas = [f"#{v[0]} de {_dinero(v[1])} del {_fecha(v[2])}"
                  for v in vales[:3]]
        if len(vales) > 3:
            lineas.append(f"y {len(vales) - 3} más")
        if len(vales) == 1:
            texto = (f"Hola {nombre}, el vale {lineas[0]} sigue sin "
                     "comprobante. Cuando lo tengas, mándame la foto.")
        else:
            texto = (f"Hola {nombre}, tienes {len(vales)} vales sin comprobante: "
                     + "; ".join(lineas) + ". Mándame las fotos cuando las tengas.")
        ids = ",".join(str(v[0]) for v in sorted(vales))
        salida.append({
            "tipo": "VALE",
            "clave": f"u{usuario_id}:{ids}",
            "usuario_id": usuario_id,
            "telefono": telefono,
            "nombre": nombre,
            "texto": texto,
            "motivo": f"{len(vales)} vale(s) sin comprobante",
        })
    return salida


def _candidatos_vales_individual(conn, cfg, ahora):
    """
    Un aviso por vale, con folio, monto, fecha y el enlace para subirlo.

    Se pide con `wa_rec_vale_individual`: es la forma accionable del aviso.
    La clave es el folio (`v<id>`), así que el dedupe diario del índice único
    es un aviso por vale y por día; el tope de por vida (`wa_rec_vale_max`) se
    cuenta por vale con esa misma clave.
    """
    por_usuario = _vales_pendientes(conn, cfg, ahora)
    salida = []
    for usuario_id, vales in por_usuario.items():
        nombre, telefono = vales[0][3], vales[0][4]
        for vale_id, monto, fecha, _nombre, _telefono in vales:
            folio = f"VL-{vale_id:05d}"
            texto = (f"Hola {nombre}, el vale {folio} por {_dinero(monto)} "
                     f"del {_fecha(fecha)} sigue sin comprobante. "
                     f"Súbelo aquí: {ENLACE_VALES}")
            salida.append({
                "tipo": "VALE",
                "clave": f"v{vale_id}",
                "usuario_id": usuario_id,
                "telefono": telefono,
                "nombre": nombre,
                "texto": texto,
                "motivo": f"vale {folio} sin comprobante",
            })
    return salida


def _candidatos_reportes(conn, cfg, ahora):
    """Un recordatorio por reporte sin firma, al técnico que lo hizo.

    Una vez que se recordó un reporte, se vuelve a recordar a la semana
    (no diariamente): se filtran aquí los que ya tienen un registro exitoso
    en los últimos 7 días en HUB_WaRecordatorios. Así el aviso es semanal
    aunque el marcador del ciclo no haya quedado bien.
    """
    if not cfg.get("reporte", True):
        return []
    # Reportes ya recordados en los últimos 7 días: se reenvían semanalmente
    # (no diariamente) para no insistir todos los días con el mismo recordatorio.
    ya_recordados = set()
    try:
        for r in _filas(conn, "SELECT Clave FROM HUB_WaRecordatorios "
                              "WHERE Tipo = %s AND Ok = 1 "
                              "AND FechaDia >= DATEADD(day, -7, GETDATE())",
                        ("REPORTE",)):
            if r and r[0]:
                ya_recordados.add(str(r[0]).strip())
    except Exception:
        pass
    salida = []
    for fila in _filas(conn, SQL_REPORTES_SIN_FIRMA,
                       (cfg.get("reporte_dias", 3),)):
        try:
            id_reporte, usuario_id = int(fila[0]), int(fila[6])
        except (TypeError, ValueError, IndexError):
            continue
        if f"r{id_reporte}" in ya_recordados:
            continue
        folio = str(fila[1] or f"RS-{id_reporte:05d}").strip()
        cliente = str(fila[2] or "").strip()
        telefono = str(fila[7] or "").strip()
        dias = int(fila[5] or 0)
        if not telefono:
            continue
        texto = (f"El reporte {folio} de {cliente or 'un cliente'} lleva "
                 f"{dias} día(s) sin firma. Comparte la liga con el cliente: "
                 f"https://field.ecc-sa.com.mx/reportes/{id_reporte}")
        salida.append({
            "tipo": "REPORTE",
            "clave": f"r{id_reporte}",
            "usuario_id": usuario_id,
            "telefono": telefono,
            "texto": texto,
            "motivo": f"reporte {folio} sin firma",
        })
    return salida


def _candidatos_guardias(conn, cfg, ahora):
    """Avisa 1 dia antes al ingeniero de guardia. Una sola notificacion.

    One-shot por guardia. Antes tambien se mandaba al grupo; ahora el
    ingeniero recibe un solo mensaje directo (el grupo ya ve la guardia en su
    resumen diario).
    """
    salida = []
    ya_recordados = set()
    try:
        for r in _filas(conn, "SELECT Clave FROM HUB_WaRecordatorios WHERE Tipo = %s AND Ok = 1", ("GUARDIA",)):
            if r and r[0]:
                ya_recordados.add(str(r[0]).strip())
    except Exception:
        pass

    for fila in _filas(conn, SQL_GUARDIAS_PROXIMAS, ()):
        try:
            id_guardia = int(fila[0])
            id_usuario = int(fila[3])
        except (TypeError, ValueError, IndexError):
            continue
        fecha_ini = str(fila[1])[:10] if fila[1] else ""
        fecha_fin = str(fila[2])[:10] if fila[2] else ""
        nombre = str(fila[6] or "Ingeniero").strip()
        telefono = str(fila[7] or "").strip()
        try:
            from datetime import datetime, timedelta
            fi = datetime.strptime(fecha_ini, "%Y-%m-%d").date()
            if fi != (ahora.date() + timedelta(days=1)):
                continue
        except Exception:
            continue

        if telefono and ("g" + str(id_guardia) + "_dir") not in ya_recordados:
            salida.append({
                "tipo": "GUARDIA",
                "clave": "g" + str(id_guardia) + "_dir",
                "usuario_id": id_usuario,
                "telefono": telefono,
                "nombre": nombre,
                "texto": ("Manana empieza tu guardia (" + fecha_ini + " a " + fecha_fin + "). " +
                          "Comparte la liga si sale un servicio: " +
                          "https://field.ecc-sa.com.mx/reportes"),
                "motivo": "guardia " + fecha_ini + " directo",
            })

    return salida


# ── Envío ────────────────────────────────────────────────────────────────────

def _enviar_seguro(enviar, telefono, texto):
    """Nunca lanza: `(ok, detalle)` aunque OpenWA explote."""
    chat = _chat(telefono)
    if not chat:
        return False, "telefono sin formato valido"
    try:
        from wa_envios import repetido
        if repetido(chat, texto):
            return False, "ya enviado hoy"
    except Exception:
        pass
    try:
        ok, detalle = enviar(chat, texto)
        return bool(ok), str(detalle or "")
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def _permitido(conn, candidato, cfg, ahora):
    """Reglas de repetición que van más allá del día."""
    if candidato["tipo"] == "KM":
        return not _km_reciente(conn, candidato["clave"],
                                candidato["usuario_id"], ahora.date())
    if candidato["tipo"] == "VALE":
        # Un solo mensaje de vales por persona y por día: eso ya lo garantiza
        # `_ya_hoy` con la clave `u<id>`. Aquí solo queda el tope de por vida.
        total = _vale_historial(conn, candidato["clave"],
                                candidato["usuario_id"])
        if total >= cfg["vale_max"]:
            return False
    return True


def _sin_saludo(texto, nombre):
    """Quita el «Hola Nombre, » para combinar varios avisos sin repetirlo."""
    texto = str(texto or "").strip()
    if nombre:
        prefijo = f"Hola {nombre}, "
        if texto.startswith(prefijo):
            return texto[len(prefijo):]
    return texto


def _texto_combinado(candidatos):
    """Un solo WhatsApp por persona con todos sus pendientes del dia."""
    if len(candidatos) == 1:
        return candidatos[0]["texto"]
    nombre = next((str(c.get("nombre") or "").strip()
                   for c in candidatos if c.get("nombre")), "")
    lineas = [f"Hola {nombre}, tienes pendientes:" if nombre
              else "Tienes pendientes:"]
    for candidato in candidatos:
        cuerpo = _sin_saludo(candidato.get("texto"), nombre)
        lineas.append(f"- {cuerpo}")
    return "\n".join(lineas)[:3900]


# ── Ciclo ────────────────────────────────────────────────────────────────────

def ciclo(ahora=None, conn=None, enviar=None, cfg=None):
    """
    Un turno completo. Devuelve `(detalle, enviados)` para el log y el
    heartbeat. No lanza por un fallo de OpenWA ni de un aviso concreto.
    """
    ahora = ahora or now_mx()
    if not en_ventana(ahora):
        return "fuera de ventana", 0

    propio = conn is None
    if propio:
        import eccsa_db
        conn = eccsa_db.get_connection()
    if enviar is None:
        import openwa_client
        enviar = openwa_client.enviar_texto

    enviados = 0
    try:
        cfg = cfg or leer_config(conn)
        if not cfg["activo"]:
            return "recordatorios apagados", 0

        candidatos = _candidatos_km(conn, cfg, ahora)
        if cfg.get("vale_individual"):
            candidatos += _candidatos_vales_individual(conn, cfg, ahora)
        else:
            candidatos += _candidatos_vales(conn, cfg, ahora)
        candidatos += _candidatos_reportes(conn, cfg, ahora)
        candidatos += _candidatos_guardias(conn, cfg, ahora)

        hoy = ahora.date()
        hoy_por_usuario = _contar_hoy(conn, hoy)
        por_usuario = {}
        orden = []
        for candidato in candidatos:
            usuario_id = candidato["usuario_id"]
            if hoy_por_usuario.get(usuario_id, 0) >= cfg["max_dia"]:
                continue
            if _ya_hoy(conn, candidato["tipo"], candidato["clave"], usuario_id, hoy):
                continue
            if candidato["tipo"] != "REPORTE" and _ya_evento(conn, candidato["tipo"], candidato["clave"], usuario_id):
                continue
            if not _permitido(conn, candidato, cfg, ahora):
                continue
            if usuario_id not in por_usuario:
                por_usuario[usuario_id] = []
                orden.append(usuario_id)
            por_usuario[usuario_id].append(candidato)

        partes = []
        for usuario_id in orden:
            lista = por_usuario[usuario_id]
            registrados = [c for c in lista
                           if _registrar(conn, c, ahora, False, "")]
            if not registrados:
                continue
            texto = _texto_combinado(registrados)
            ok, detalle = _enviar_seguro(enviar, registrados[0]["telefono"],
                                         texto)
            if ok:
                for candidato in registrados:
                    _marcar_enviado(conn, candidato, ahora)
                enviados += 1
                hoy_por_usuario[usuario_id] = (
                    hoy_por_usuario.get(usuario_id, 0) + 1)
                partes.append("recordatorio")
            else:
                for candidato in registrados:
                    _marcar_fallo(conn, candidato, ahora, detalle)
                motivos = ", ".join(c["motivo"] for c in registrados)
                _log(f"no se pudo enviar {motivos} a {usuario_id}: {detalle}")

        if not partes:
            return "nada que mandar", 0
        return f"enviados: recordatorios={len(partes)}", enviados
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

    _log(f"recordatorios de WhatsApp iniciados (ciclo={WA_REC_CICLO_SEG}s)")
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
        # El latido va SIEMPRE: un worker que no reporta se ve igual que uno
        # trabado, y esa confusión ya costó caro una vez.
        try:
            heartbeat(WORKER, detail=detalle, count=enviados)
        except Exception:
            pass
        time.sleep(WA_REC_CICLO_SEG)


if __name__ == "__main__":
    main()
