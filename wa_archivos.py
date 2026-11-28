"""
Busqueda de archivos del repositorio para el bot de WhatsApp
============================================================

`buscar(usuario_id, consulta, limite=5, conn=None)` devuelve los archivos de
`HUB_FileIndex` (el indice que llena `file_indexer` desde el Fileserver) que se
parecen a `consulta` en el nombre o en la ruta.

Contrato:

    buscar(usuario_id, consulta, limite=5, conn=None) -> list[dict]

- Solo personal registrado: el llamador ya valida el telefono, aqui se exige
  un `usuario_id` entero y positivo. Con 0, None o un texto no se toca la base.
- Se busca con `LIKE %consulta%` en `Nombre` y en `RutaCompleta`, solo archivos
  (`EsCarpeta = 0`), del mas reciente al mas viejo (`FechaModificado DESC`) y
  como maximo `limite` resultados (1..10).
- Una consulta de menos de 3 caracteres devuelve lista vacia: con una o dos
  letras el `LIKE` arrastra media tabla y no sirve de nada.
- `%`, `_` y `[` escritos por el usuario se escapan: sin eso buscarian
  "cualquier cosa" y devolverian el repositorio entero.
- Cada resultado es `{nombre, carpeta, fecha, extension, tamano}`.
  `carpeta` es `RutaPadre` y NUNCA se devuelve `RutaCompleta`: el bot no debe
  repartir la ruta del servidor. `fecha` viene corta («12 nov»); si el archivo
  es de otro anio, lleva el anio.
- Cualquier error de base devuelve lista vacia y se registra en el log. Este
  modulo nunca lanza: el bot prefiere decir que no encontro nada antes que
  quedarse callado.

    python -m unittest tests.test_wa_archivos -v
"""
from datetime import datetime

from tz_mx import now_mx

LARGO_CONSULTA = 100
MIN_CONSULTA = 3
LIMITE_MAX = 10
LIMITE_DEFECTO = 5

MESES = ("ene", "feb", "mar", "abr", "may", "jun",
         "jul", "ago", "sep", "oct", "nov", "dic")

# `TOP (%s)` y no `TOP %s`: pymssql manda el parametro como texto y SQL Server
# pide parentesis para un TOP parametrizado.
SQL_BUSCAR = """
    SELECT TOP (%s) Nombre, RutaPadre, FechaModificado, Extension, Tamanio
    FROM HUB_FileIndex
    WHERE EsCarpeta = 0
      AND (Nombre LIKE %s OR RutaCompleta LIKE %s)
    ORDER BY FechaModificado DESC, Id DESC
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
    a mano buscaria "cualquier cosa" y devolveria el repositorio entero.
    """
    limpio = consulta.replace("[", "[[]").replace("%", "[%]").replace("_", "[_]")
    return f"%{limpio}%"


def _limite(valor):
    try:
        numero = int(valor)
    except (TypeError, ValueError):
        return LIMITE_DEFECTO
    return max(1, min(numero, LIMITE_MAX))


def _fecha(valor, ahora=None):
    """Fecha corta de WhatsApp («12 nov»); con anio si no es el actual."""
    if isinstance(valor, datetime):
        ahora = ahora or now_mx()
        mes = MESES[valor.month - 1]
        if valor.year == ahora.year:
            return f"{valor.day} {mes}"
        return f"{valor.day} {mes} {valor.year}"
    return _texto(valor)


def _tamanio(valor):
    try:
        return int(valor or 0)
    except (TypeError, ValueError):
        return 0


# ─── Busqueda ────────────────────────────────────────────────────────────────

def buscar(usuario_id, consulta, limite=LIMITE_DEFECTO, conn=None):
    """
    Archivos del repositorio que se parecen a `consulta`.

    Nunca lanza: ante cualquier error devuelve una lista vacia, porque el bot
    prefiere decir "no encontre nada" que quedarse callado o caerse.
    """
    if _propio(usuario_id) is None:
        return []
    consulta = _texto(consulta, LARGO_CONSULTA)
    if len(consulta) < MIN_CONSULTA:
        return []

    try:
        patron = _patron(consulta)
        filas = _filas(_conexion(conn), SQL_BUSCAR,
                       (_limite(limite), patron, patron))
    except Exception as exc:
        print(f"[wa_archivos] no se pudo buscar en el repositorio: {exc}")
        return []

    ahora = now_mx()
    return [{
        "nombre": _texto(f[0]),
        "carpeta": _texto(f[1]),
        "fecha": _fecha(f[2], ahora),
        "extension": _texto(f[3]),
        "tamano": _tamanio(f[4]),
    } for f in filas]
