"""
wa_eventos_diarios.py — felicitaciones y cotizaciones listas para facturar
=========================================================================

Un solo worker para los avisos de las 9:00:

1. Cumpleaños y aniversarios del Team ECCSA:
   - mensaje personal y emotivo al festejado;
   - aviso a los demás colaboradores con WhatsApp.
2. Cotizaciones de materiales en estado "lista para facturar" (`Color = 1`):
   - resumen diario al autor de cada cotización;
   - copia a facturación (Rosy y Priscila).

Nada se manda dos veces el mismo día: cada aviso se registra en
`HUB_WaRecordatorios` con una clave por persona y fecha.

    python -m unittest tests.test_wa_eventos_diarios -v
"""
import os
import sys
import time
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import eccsa_db as db                                  # noqa: E402
import openwa_client as ow                             # noqa: E402
from tz_mx import now_mx                               # noqa: E402
from worker_heartbeat import heartbeat                 # noqa: E402

WORKER = "wa_eventos_diarios"
CICLO_SEG = max(60, int(os.environ.get("WA_EVENTOS_CICLO_SEG") or 300))
HORA = 9
MINUTO_MAX = 15
ENLACE_COT = "https://admon.ecc-sa.com.mx/cotizaciones"

SQL_USUARIOS = (
    "SELECT u.Id, u.Nombre, u.FechaNacimiento, u.FechaIngreso, u.CurpRfc, "
    "       w.Telefono "
    "FROM HUB_Users u JOIN HUB_UsuariosWhatsapp w ON w.IdUsuario = u.Id "
    "WHERE u.Activo = 1 AND w.Activo = 1 "
    "AND LTRIM(RTRIM(ISNULL(w.Telefono, ''))) <> ''"
)
SQL_COTIZACIONES = (
    "SELECT i.Folio, i.IdCliente, c.Cliente, i.Contacto, i.Descripcion, "
    "       i.Fecha, i.Autor, i.Nota "
    "FROM IndiceMateriales i "
    "LEFT JOIN Clientes c ON c.IdCliente = i.IdCliente "
    "WHERE i.Color = 1 "
    "ORDER BY i.Fecha ASC, i.Folio ASC"
)
SQL_CONFIG = (
    "SELECT Clave, CAST(Valor AS VARCHAR(200)) AS Valor FROM HUB_Config "
    "WHERE Clave IN ('wa_eventos_activo', 'wa_cotiza_copia')"
)


def _log(mensaje):
    print(f"[{WORKER} {time.strftime('%Y-%m-%d %H:%M:%S')}] {mensaje}", flush=True)


def _filas(conn, sql, params=()):
    cur = conn.cursor(as_dict=True)
    try:
        cur.execute(sql, params)
        return cur.fetchall() or []
    finally:
        try:
            cur.close()
        except Exception:
            pass


def _config(conn):
    valores = {}
    try:
        for fila in _filas(conn, SQL_CONFIG):
            valores[str(fila.get("Clave"))] = str(fila.get("Valor") or "").strip()
    except Exception as exc:
        _log(f"sin configuración: {exc}")
    activo = str(valores.get("wa_eventos_activo") or "1").lower() not in (
        "0", "false", "no", "off")
    copia = valores.get("wa_cotiza_copia") or "11,4"
    ids = []
    for trozo in copia.replace(";", ",").split(","):
        try:
            ids.append(int(trozo.strip()))
        except ValueError:
            pass
    return activo, ids


def _ya_enviado(conn, tipo, clave, id_usuario, dia):
    filas = _filas(
        conn,
        "SELECT COUNT(*) AS Total FROM HUB_WaRecordatorios "
        "WHERE Tipo = %s AND Clave = %s AND IdUsuario = %s AND FechaDia = %s",
        (tipo, clave, id_usuario, dia))
    return bool(filas and filas[0][0])


def _registrar(conn, tipo, clave, id_usuario, dia, ok, detalle=""):
    try:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO HUB_WaRecordatorios "
            "(Tipo, Clave, IdUsuario, FechaDia, Enviado, Ok, Detalle) "
            "VALUES (%s, %s, %s, %s, GETDATE(), %s, %s)",
            (tipo, clave, id_usuario, dia, 1 if ok else 0, str(detalle)[:200]))
        conn.commit()
    except Exception as exc:
        _log(f"no se pudo registrar {tipo}/{clave}: {exc}")


def _enviar(telefono, texto):
    try:
        ok, detalle = ow.enviar_texto(ow.normalizar_chat_id(telefono), texto)
        return ok, detalle
    except Exception as exc:
        return False, str(exc)


def _fecha_corta(valor):
    if isinstance(valor, date):
        return f"{valor.day} {('ene','feb','mar','abr','may','jun','jul','ago','sep','oct','nov','dic')[valor.month - 1]}"
    return ""


def _anios(desde, hoy):
    if not isinstance(desde, date):
        return 0
    años = hoy.year - desde.year
    if (hoy.month, hoy.day) < (desde.month, desde.day):
        años -= 1
    return max(0, años)


def _nacimiento(fila):
    """
    Fecha de nacimiento: `FechaNacimiento` o, si falta, los primeros dígitos
    del CURP, igual que el Dashboard (`api/datos.py::_personas`).

    CURP: posiciones 5-6 año, 7-8 mes, 9-10 día. Año de dos dígitos: mayor a
    30 es 1900+, el resto 2000+.
    """
    valor = fila.get("FechaNacimiento")
    if isinstance(valor, date):
        return valor
    curp = str(fila.get("CurpRfc") or "").strip().upper()
    if len(curp) < 10:
        return None
    try:
        anio = int(curp[4:6])
        mes = int(curp[6:8])
        dia = int(curp[8:10])
        anio += 1900 if anio > 30 else 2000
        return date(anio, mes, dia)
    except (TypeError, ValueError):
        return None


def _eventos(conn, hoy):
    eventos = []
    for fila in _filas(conn, SQL_USUARIOS):
        nacimiento = _nacimiento(fila)
        ingreso = fila.get("FechaIngreso")
        cumple = isinstance(nacimiento, date) and (
            nacimiento.month, nacimiento.day) == (hoy.month, hoy.day)
        aniversario = isinstance(ingreso, date) and (
            ingreso.month, ingreso.day) == (hoy.month, hoy.day)
        if cumple or aniversario:
            eventos.append({
                "id": int(fila.get("Id")),
                "nombre": str(fila.get("Nombre") or "").strip(),
                "telefono": str(fila.get("Telefono") or "").strip(),
                "cumple": cumple,
                "aniversario": aniversario,
                "anios": _anios(ingreso, hoy) if aniversario else 0,
            })
    return eventos


def _texto_personal(evento):
    nombre = evento["nombre"].split(" ")[0]
    partes = []
    if evento["cumple"]:
        partes.append(
            f"¡Feliz cumpleaños, {nombre}! Hoy ECCSA celebra contigo. "
            "Gracias por ser parte de esta familia y por todo lo que pones "
            "cada día. Que tengas un gran día. Y que el pastel no se atore "
            "en la banda transportadora.")
    if evento["aniversario"]:
        partes.append(
            f"¡{evento['anios']} años en ECCSA, {nombre}! Gracias por tu "
            "compromiso y por hacer equipo. Esta familia crece contigo. "
            "Ya eres parte del inventario permanente: no se vende ni se da "
            "de baja.")
    return "\n\n".join(partes)


def _texto_grupal(eventos, hoy):
    lineas = ["Hoy está de fiesta alguien de la familia ECCSA:"]
    for evento in eventos:
        if evento["cumple"]:
            lineas.append(
                f"- {evento['nombre']} cumple años. Felicítalo cuando lo veas.")
        if evento["aniversario"]:
            lineas.append(
                f"- {evento['nombre']} cumple {evento['anios']} años en ECCSA. "
                "Felicítalo cuando lo veas.")
    lineas.append("En ECCSA celebramos a nuestra gente.")
    return "\n".join(lineas)


def felicitaciones(conn, hoy=None):
    """Manda felicitaciones y avisos. Devuelve cuántos mensajes salieron."""
    hoy = hoy or now_mx().date()
    activo, _copia = _config(conn)
    if not activo:
        return 0
    eventos = _eventos(conn, hoy)
    if not eventos:
        return 0
    enviados = 0
    festejados = {e["id"] for e in eventos}
    for evento in eventos:
        if _ya_enviado(conn, "FESTEJO", f"p{evento['id']}", evento["id"], hoy):
            continue
        ok, detalle = _enviar(evento["telefono"], _texto_personal(evento))
        _registrar(conn, "FESTEJO", f"p{evento['id']}", evento["id"], hoy,
                   ok, detalle)
        enviados += 1 if ok else 0

    texto = _texto_grupal(eventos, hoy)
    for fila in _filas(conn, SQL_USUARIOS):
        uid = int(fila.get("Id"))
        if uid in festejados:
            continue
        if _ya_enviado(conn, "FESTEJO", f"g{hoy.isoformat()}", uid, hoy):
            continue
        ok, detalle = _enviar(str(fila.get("Telefono") or ""), texto)
        _registrar(conn, "FESTEJO", f"g{hoy.isoformat()}", uid, hoy,
                   ok, detalle)
        enviados += 1 if ok else 0
    return enviados


def _linea_cotizacion(fila, hoy):
    folio = str(fila.get("Folio") or "").strip()
    cliente = str(fila.get("Cliente") or fila.get("IdCliente") or "").strip()
    fecha = fila.get("Fecha")
    dias = (hoy - fecha).days if isinstance(fecha, date) else 0
    desc = " ".join(str(fila.get("Descripcion") or "").split())[:70]
    return (f"- {folio} · {cliente} · {_fecha_corta(fecha)} · {dias} día(s)\n"
            f"  {desc}\n  {ENLACE_COT}/{folio}")


def _resumen_cotizaciones(filas, hoy, encabezado):
    if not filas:
        return None
    lineas = [encabezado, ""]
    for fila in filas[:10]:
        lineas.append(_linea_cotizacion(fila, hoy))
    if len(filas) > 10:
        lineas.append(f"... y {len(filas) - 10} más en Admon.")
    lineas.append("")
    lineas.append(f"Total listas para facturar: {len(filas)}.")
    return "\n".join(lineas)


def cotizaciones(conn, hoy=None):
    """Recordatorio diario de cotizaciones listas para facturar."""
    hoy = hoy or now_mx().date()
    filas = _filas(conn, SQL_COTIZACIONES)
    if not filas:
        return 0
    activo, copia = _config(conn)
    if not activo:
        return 0

    por_autor = {}
    for fila in filas:
        autor = str(fila.get("Autor") or "").strip()
        por_autor.setdefault(autor, []).append(fila)

    telefonos = {
        str(f.get("Nombre") or "").strip(): str(f.get("Telefono") or "").strip()
        for f in _filas(conn, SQL_USUARIOS)
    }
    usuarios = {
        str(f.get("Nombre") or "").strip(): int(f.get("Id"))
        for f in _filas(conn, SQL_USUARIOS)
    }

    enviados = 0
    for autor, lista in por_autor.items():
        telefono = telefonos.get(autor)
        uid = usuarios.get(autor)
        if not telefono or not uid:
            continue
        if _ya_enviado(conn, "COTIZACION", f"q{hoy.isoformat()}", uid, hoy):
            continue
        texto = _resumen_cotizaciones(
            lista, hoy,
            f"Tienes {len(lista)} cotización(es) listas para facturar:")
        ok, detalle = _enviar(telefono, texto)
        _registrar(conn, "COTIZACION", f"q{hoy.isoformat()}", uid, hoy,
                   ok, detalle)
        enviados += 1 if ok else 0

    if copia:
        texto = _resumen_cotizaciones(
            filas, hoy,
            "Cotizaciones listas para facturar en Admon:")
        for uid in copia:
            telefono = next((t for n, t in telefonos.items()
                             if usuarios.get(n) == uid), "")
            if not telefono:
                continue
            if _ya_enviado(conn, "COTIZACION", f"c{hoy.isoformat()}", uid, hoy):
                continue
            ok, detalle = _enviar(telefono, texto)
            _registrar(conn, "COTIZACION", f"c{hoy.isoformat()}", uid, hoy,
                       ok, detalle)
            enviados += 1 if ok else 0
    return enviados


def ciclo():
    hoy = now_mx()
    if hoy.hour != HORA or hoy.minute > MINUTO_MAX:
        return "fuera de la hora", 0
    conn = db.get_connection()
    try:
        enviados = felicitaciones(conn, hoy.date())
        enviados += cotizaciones(conn, hoy.date())
        return f"{enviados} mensaje(s)", enviados
    except Exception as exc:
        _log(f"falló el ciclo: {exc}")
        return f"error: {exc}"[:200], 0
    finally:
        try:
            conn.close()
        except Exception:
            pass


def main():
    _log(f"eventos diarios iniciado (ciclo {CICLO_SEG} s, hora {HORA}:00)")
    while True:
        detalle, total = ciclo()
        heartbeat(WORKER, detail=detalle, count=total)
        time.sleep(CICLO_SEG)


if __name__ == "__main__":
    main()
