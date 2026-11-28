"""
Busqueda de correo para el bot de WhatsApp
==========================================

`buscar(usuario_id, consulta, limite=5, conn=None)` devuelve los mensajes de
`HUB_MailboxMensajes` que se parecen a `consulta`, SOLO en los buzones que el
usuario tiene asignados.

La regla de acceso NO se inventa aqui: es la de la app Mailbox.

  1. `HUB_Users.AccesoMailbox = 1` y `Activo = 1`. Es lo que exige
     `require_mailbox` de Mailbox: si a alguien se le quita el permiso, pierde
     el acceso en la siguiente peticion.
  2. Cada buzon se asigna uno por uno en `HUB_MailboxCuentasLinks`
     (`IdCuenta`, `IdUsuario`). Tener `AccesoMailbox` NO da acceso a todos los
     buzones: `_cuenta_del_usuario` de Mailbox comprueba el vinculo por cuenta.

Las dos condiciones se aplican en la misma consulta, para que no exista un
camino en el que el permiso se revise y el vinculo no (ni al reves).

Contrato:

    buscar(usuario_id, consulta, limite=5, conn=None) -> list[dict]
    cuentas_visibles(usuario_id, conn=None) -> list[str]
    puede_ver_cuenta(usuario_id, cuenta, conn=None) -> bool

- Cada resultado es `{fecha, de, asunto, cuenta, fragmento}`. `fragmento` es el
  `Extracto` que ya guarda el worker (nunca el cuerpo completo) y NUNCA se
  devuelven adjuntos.
- Se busca en asunto, remitente y extracto. El cuerpo no se consulta: vive en
  disco, y `Extracto` es justo el resumen que dejo el worker al indexar.
- Solo los ultimos 12 meses y como maximo `limite` resultados (1..20), del mas
  reciente al mas viejo. Se excluyen los mensajes con `Eliminado = 1`.
- `cuentas_visibles` devuelve los nombres (`Alias`, o `Email` si no hay alias)
  de esos buzones; `puede_ver_cuenta` acepta alias o correo, sin distinguir
  mayusculas.
- Sin permiso, sin cuentas, consulta vacia o error de base: lista vacia. El
  llamador decide el texto. Este modulo nunca lanza.

    python -m unittest tests.test_wa_correo -v
"""
from datetime import datetime

from tz_mx import now_mx

LARGO_CONSULTA = 100
LARGO_FRAGMENTO = 160
LIMITE_MAX = 20
LIMITE_DEFECTO = 5

# Permiso y vinculo en una sola consulta: si cualquiera de los dos falta, no
# hay filas y no se busca nada.
SQL_CUENTAS = """
    SELECT c.Id, c.Alias, c.Email
    FROM HUB_Users u
    INNER JOIN HUB_MailboxCuentasLinks l ON l.IdUsuario = u.Id
    INNER JOIN HUB_MailboxCuentas c ON c.Id = l.IdCuenta
    WHERE u.Id = %s AND u.Activo = 1 AND u.AccesoMailbox = 1
    ORDER BY c.Id
"""

# `TOP (%s)` y no `TOP %s`: pymssql manda el parametro como texto y SQL Server
# pide parentesis para un TOP parametrizado.
SQL_BUSCAR = """
    SELECT TOP (%s) m.FechaCorreo, m.RemitenteNombre, m.RemitenteEmail,
           m.Asunto, m.Extracto, c.Alias, c.Email
    FROM HUB_MailboxMensajes m
    INNER JOIN HUB_MailboxCuentas c ON c.Id = m.IdCuenta
    INNER JOIN HUB_MailboxCuentasLinks l ON l.IdCuenta = m.IdCuenta
    WHERE l.IdUsuario = %s
      AND m.Eliminado = 0
      AND m.FechaCorreo >= %s
      AND (m.Asunto LIKE %s OR m.RemitenteNombre LIKE %s
           OR m.RemitenteEmail LIKE %s OR m.Extracto LIKE %s)
    ORDER BY m.FechaCorreo DESC, m.Id DESC
"""


# ─── Utilidades ──────────────────────────────────────────────────────────────

def _propio(usuario_id):
    """Id entero y positivo, o None (un telefono o un texto no es usuario)."""
    try:
        numero = int(usuario_id)
    except (TypeError, ValueError):
        return None
    return numero if numero > 0 else None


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
            pass


def _texto(valor, largo=None):
    """Cadena limpia (espacios colapsados) y, si se pide, recortada."""
    txt = " ".join(str(valor or "").split())
    if largo is not None and len(txt) > largo:
        return txt[:largo - 1].rstrip() + "…"
    return txt


def _patron(consulta):
    """
    Patron LIKE con los comodines del usuario escapados: un `%` o un `_` escrito
    a mano buscaria "cualquier cosa" y devolveria el buzon entero.
    """
    limpio = consulta.replace("[", "[[]").replace("%", "[%]").replace("_", "[_]")
    return f"%{limpio}%"


def _hace_un_anio(ahora):
    """El mismo dia de hace 12 meses (29 de febrero cae al 28)."""
    try:
        return ahora.replace(year=ahora.year - 1)
    except ValueError:
        return ahora.replace(year=ahora.year - 1, day=28)


def _limite(valor):
    try:
        numero = int(valor)
    except (TypeError, ValueError):
        return LIMITE_DEFECTO
    return max(1, min(numero, LIMITE_MAX))


def _fecha(valor):
    """Fecha de la base en el formato que ya usa la API de Mailbox."""
    if isinstance(valor, datetime):
        return valor.strftime("%Y-%m-%d %H:%M")
    return _texto(valor)


def _de(nombre, correo):
    return _texto(nombre) or _texto(correo)


def _nombre_cuenta(alias, correo):
    return _texto(alias) or _texto(correo)


# ─── Acceso ──────────────────────────────────────────────────────────────────

def _cuentas(usuario_id, conn):
    """Filas `(Id, Alias, Email)` de los buzones que el usuario puede ver."""
    propio = _propio(usuario_id)
    if propio is None:
        return []
    return _filas(conn, SQL_CUENTAS, (propio,))


def cuentas_visibles(usuario_id, conn=None):
    """
    Nombres de los buzones asignados al usuario (vacio si no tiene permiso).
    """
    try:
        if _propio(usuario_id) is None:
            return []
        filas = _cuentas(usuario_id, _conexion(conn))
        return [_nombre_cuenta(f[1], f[2]) for f in filas if _nombre_cuenta(f[1], f[2])]
    except Exception as exc:
        print(f"[wa_correo] no se pudieron leer las cuentas: {exc}")
        return []


def puede_ver_cuenta(usuario_id, cuenta, conn=None):
    """True si `cuenta` (alias o correo) esta asignada a ese usuario."""
    buscada = _texto(cuenta).casefold()
    if not buscada:
        return False
    try:
        if _propio(usuario_id) is None:
            return False
        for fila in _cuentas(usuario_id, _conexion(conn)):
            nombres = (_texto(fila[1]).casefold(), _texto(fila[2]).casefold())
            if buscada in nombres:
                return True
        return False
    except Exception as exc:
        print(f"[wa_correo] no se pudo comprobar la cuenta: {exc}")
        return False


# ─── Busqueda ────────────────────────────────────────────────────────────────

def buscar(usuario_id, consulta, limite=LIMITE_DEFECTO, conn=None):
    """
    Mensajes que se parecen a `consulta` en los buzones del usuario.

    Nunca lanza: ante cualquier error devuelve una lista vacia, porque el bot
    prefiere decir "no encontre nada" que quedarse callado o caerse.
    """
    consulta = _texto(consulta, LARGO_CONSULTA)
    if _propio(usuario_id) is None or not consulta:
        return []

    try:
        conn = _conexion(conn)
        # La consulta de cuentas es tambien el chequeo de permiso: sin filas no
        # hay AccesoMailbox ni buzon asignado, y no se toca la tabla de correo.
        if not _cuentas(usuario_id, conn):
            return []

        patron = _patron(consulta)
        desde = _hace_un_anio(now_mx())
        filas = _filas(conn, SQL_BUSCAR,
                       (_limite(limite), _propio(usuario_id), desde,
                        patron, patron, patron, patron))
    except Exception as exc:
        print(f"[wa_correo] no se pudo buscar en el correo: {exc}")
        return []

    return [{
        "fecha": _fecha(f[0]),
        "de": _de(f[1], f[2]),
        "asunto": _texto(f[3]),
        "cuenta": _nombre_cuenta(f[5], f[6]),
        "fragmento": _texto(f[4], LARGO_FRAGMENTO),
    } for f in filas]
