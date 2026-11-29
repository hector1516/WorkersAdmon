"""
wa_clientes.py — Clientes identificados por su teléfono de WhatsApp
===================================================================
El bot recibe el número de quien escribe (`5218123211516@c.us`). Antes de
preguntar «¿de qué cliente eres?», este módulo dice si el número ya está
vinculado a un cliente de `Clientes` (la tabla de ECCSA_Admon).

La tabla es `HUB_ClientesWhatsapp` (migración 0079). Los vínculos los da de
alta una persona desde el panel; aquí no se inventan teléfonos.

Contrato:

    normalizar(telefono) -> "8123211516" o "" (menos de 10 dígitos)
    por_telefono(telefono, conn=None) -> {id, nombre, contacto, telefono} | None
    vincular(id_cliente, telefono, contacto=None, conn=None) -> dict
    desvincular(id_cliente, telefono=None, conn=None) -> dict
    listar(conn=None) -> [dict, ...]

`vincular` devuelve siempre un dict con `ok`. Cuando falla, `motivo` es uno de:
`cliente_invalido`, `telefono_invalido`, `cliente_inexistente`,
`telefono_en_uso`, `sin_base`. El panel traduce el motivo a un código HTTP.

Regla de oro: **nunca lanza**. Si SQL Server no está o la migración aún no se
aplicó, el bot sigue funcionando sin identificar al cliente: `por_telefono`
devuelve None, `listar` devuelve [] y `vincular`/`desvincular` devuelven
`ok: False`.
"""
import logging
import re

log = logging.getLogger("wa_clientes")

LARGO_TELEFONO = 10          # dígitos que se comparan (México)
MAX_ID_CLIENTE = 20
MAX_CONTACTO = 120


# ── utilidades ───────────────────────────────────────────────────────────────
def _conexion(conn):
    """Devuelve la conexión a usar. La cacheada de eccsa_db NO se cierra."""
    if conn is not None:
        return conn
    import eccsa_db
    return eccsa_db.get_connection()


def normalizar(telefono):
    """
    Deja solo dígitos y devuelve los últimos 10.

    Acepta lo que llega de WhatsApp (`5218123211516@c.us`) o lo que escribe
    una persona (`+52 1 (81) 2345-6789`). Menos de 10 dígitos no es un
    teléfono completo: devuelve "" y quien llama lo trata como desconocido.
    """
    digitos = re.sub(r"\D", "", str(telefono or ""))
    if len(digitos) < LARGO_TELEFONO:
        return ""
    return digitos[-LARGO_TELEFONO:]


def _texto(valor, limite):
    return (str(valor).strip() if valor is not None else "")[:limite]


def _fila_a_dict(fila):
    """Fila de la consulta con `Cliente` → forma pública."""
    return {
        "id": (fila.get("IdCliente") or "").strip(),
        "nombre": (fila.get("Nombre") or "").strip(),
        "contacto": (fila.get("Contacto") or "").strip(),
        "telefono": (fila.get("Telefono") or "").strip(),
    }


# ── lectura ──────────────────────────────────────────────────────────────────
def por_telefono(telefono, conn=None):
    """
    Cliente vinculado a ese número, o None.

    Busca solo vínculos activos y compara los últimos 10 dígitos guardados,
    así que el formato del número de entrada no importa.
    """
    numero = normalizar(telefono)
    if not numero:
        return None
    try:
        conexion = _conexion(conn)
        with conexion.cursor(as_dict=True) as cur:
            cur.execute(
                "SELECT TOP 1 w.IdCliente, w.Telefono, w.Contacto, "
                "       c.Cliente AS Nombre "
                "FROM HUB_ClientesWhatsapp w "
                "LEFT JOIN Clientes c ON c.IdCliente = w.IdCliente "
                "WHERE w.Activo = 1 AND RIGHT(w.Telefono, 10) = %s "
                "ORDER BY w.FechaActualizado DESC, w.Id DESC", (numero,))
            fila = cur.fetchone()
    except Exception as e:
        log.warning("no se pudo buscar el cliente de %s: %s", numero, e)
        return None
    return _fila_a_dict(fila) if fila else None


def listar(conn=None):
    """Todos los vínculos (activos e inactivos) para la pestaña del panel."""
    try:
        conexion = _conexion(conn)
        with conexion.cursor(as_dict=True) as cur:
            cur.execute(
                "SELECT w.IdCliente, w.Telefono, w.Contacto, w.Activo, "
                "       w.FechaActualizado, c.Cliente AS Nombre "
                "FROM HUB_ClientesWhatsapp w "
                "LEFT JOIN Clientes c ON c.IdCliente = w.IdCliente "
                "ORDER BY ISNULL(c.Cliente, w.IdCliente), w.Id")
            filas = list(cur.fetchall() or [])
    except Exception as e:
        log.warning("no se pudieron listar los clientes de WhatsApp: %s", e)
        return []

    items = []
    for fila in filas:
        item = _fila_a_dict(fila)
        item["activo"] = bool(fila.get("Activo"))
        item["fecha_actualizado"] = (
            fila.get("FechaActualizado").isoformat(timespec="seconds")
            if hasattr(fila.get("FechaActualizado"), "isoformat")
            else fila.get("FechaActualizado"))
        items.append(item)
    return items


# ── altas y bajas ────────────────────────────────────────────────────────────
def vincular(id_cliente, telefono, contacto=None, conn=None):
    """
    Liga un teléfono con un cliente. Devuelve `{ok: True, ...}` o
    `{ok: False, motivo, error}`.

    Reglas:
      * el cliente tiene que existir en `Clientes`;
      * el teléfono necesita al menos 10 dígitos;
      * un teléfono pertenece a un solo cliente (si ya es de otro, falla);
      * repetir el mismo vínculo lo reactiva y actualiza contacto/fecha.
    """
    idc = _texto(id_cliente, MAX_ID_CLIENTE)
    if not idc:
        return {"ok": False, "motivo": "cliente_invalido",
                "error": "Elige un cliente."}

    numero = normalizar(telefono)
    if not numero:
        return {"ok": False, "motivo": "telefono_invalido",
                "error": "El teléfono debe tener al menos 10 dígitos."}

    contacto_texto = _texto(contacto, MAX_CONTACTO) or None
    conexion = None
    try:
        conexion = _conexion(conn)

        with conexion.cursor(as_dict=True) as cur:
            cur.execute(
                "SELECT TOP 1 Cliente FROM Clientes WHERE IdCliente = %s",
                (idc,))
            cliente = cur.fetchone()
        if not cliente:
            return {"ok": False, "motivo": "cliente_inexistente",
                    "error": f"No existe el cliente {idc}."}
        nombre = (cliente.get("Cliente") or "").strip()

        with conexion.cursor(as_dict=True) as cur:
            cur.execute(
                "SELECT TOP 1 IdCliente FROM HUB_ClientesWhatsapp "
                "WHERE RIGHT(Telefono, 10) = %s AND IdCliente <> %s",
                (numero, idc))
            otro = cur.fetchone()
        if otro:
            return {"ok": False, "motivo": "telefono_en_uso",
                    "error": "Ese teléfono ya está vinculado a otro cliente."}

        with conexion.cursor(as_dict=True) as cur:
            cur.execute(
                "SELECT TOP 1 Id FROM HUB_ClientesWhatsapp "
                "WHERE IdCliente = %s AND RIGHT(Telefono, 10) = %s",
                (idc, numero))
            existente = cur.fetchone()

        with conexion.cursor() as cur:
            if existente:
                cur.execute(
                    "UPDATE HUB_ClientesWhatsapp "
                    "SET Telefono = %s, Contacto = %s, Activo = 1, "
                    "    FechaActualizado = GETDATE() "
                    "WHERE Id = %s",
                    (numero, contacto_texto, existente.get("Id")))
            else:
                cur.execute(
                    "INSERT INTO HUB_ClientesWhatsapp "
                    "(IdCliente, Telefono, Contacto, Activo, "
                    " FechaActualizado) "
                    "VALUES (%s, %s, %s, 1, GETDATE())",
                    (idc, numero, contacto_texto))
        conexion.commit()

        return {"ok": True, "id": idc, "nombre": nombre, "telefono": numero,
                "contacto": contacto_texto or ""}
    except Exception as e:
        log.warning("no se pudo vincular %s con %s: %s", idc, numero, e)
        try:
            if conexion is not None:
                conexion.rollback()
        except Exception:
            pass
        return {"ok": False, "motivo": "sin_base",
                "error": "No se pudo guardar el vínculo."}


def desvincular(id_cliente, telefono=None, conn=None):
    """
    Quita el vínculo de un cliente. Sin `telefono` quita todos los suyos;
    con `telefono` quita solo ese número.
    """
    idc = _texto(id_cliente, MAX_ID_CLIENTE)
    if not idc:
        return {"ok": False, "motivo": "cliente_invalido", "filas": 0,
                "error": "Falta el cliente."}

    numero = normalizar(telefono) if telefono not in (None, "") else ""
    conexion = None
    try:
        conexion = _conexion(conn)
        with conexion.cursor() as cur:
            if numero:
                cur.execute(
                    "DELETE FROM HUB_ClientesWhatsapp "
                    "WHERE IdCliente = %s AND RIGHT(Telefono, 10) = %s",
                    (idc, numero))
            else:
                cur.execute(
                    "DELETE FROM HUB_ClientesWhatsapp WHERE IdCliente = %s",
                    (idc,))
            filas = int(cur.rowcount or 0)
        conexion.commit()
        return {"ok": True, "filas": filas}
    except Exception as e:
        log.warning("no se pudo desvincular a %s: %s", idc, e)
        try:
            if conexion is not None:
                conexion.rollback()
        except Exception:
            pass
        return {"ok": False, "motivo": "sin_base", "filas": 0,
                "error": "No se pudo quitar el vínculo."}


__all__ = ["normalizar", "por_telefono", "vincular", "desvincular", "listar"]
