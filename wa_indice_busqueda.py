"""
Indice local de archivos del repositorio para el bot de WhatsApp
================================================================

SQL Server (`ECCSA_Admon`) no tiene RAM y `HUB_FileIndex` (unas 562 mil
filas) no se puede consultar con `LIKE` ni ordenar por fecha: la consulta se
queda colgada y expira a los 60 s, incluso con `TOP 5`. Tampoco hay full-text
instalado.

Este modulo mantiene un indice SQLite **dentro del contenedor**, construido
desde `HUB_FileIndex` sin ordenar ni filtrar en SQL. Es a la vez la libreria
que usa `wa_archivos` y el worker que lo reconstruye cada 24 h:

    construir(conn=None, ruta=None) -> int      # filas indexadas
    buscar(consulta, limite=5) -> list[dict]    # {nombre, carpeta, fecha,
                                                #  extension, tamano}
    disponible() -> bool                        # existe el archivo
    estado() -> dict                            # {disponible, total, generado}

Reglas:

- Se lee por lotes de `LOTE` filas, paginando por `Id` (nunca `OFFSET`):
  `WHERE Id > %s AND EsCarpeta = 0 ORDER BY Id`. `ORDER BY Id` sobre la PK es
  barato; lo caro era `ORDER BY FechaModificado` y los `LIKE` en SQL Server.
- Se escribe en un archivo temporal y al final se hace `os.replace`: si un
  lote falla, el indice bueno anterior se queda intacto. Nunca se carga la
  tabla completa en memoria; se inserta lote a lote.
- `fecha` se guarda corta (`YYYY-MM-DD`), que es todo lo que necesita el bot.
- Si SQLite trae FTS5, se crea `archivos_fts` (nombre + carpeta) y se busca
  con `MATCH` por prefijo. Si no, queda un indice normal sobre `nombre` y se
  busca con `LIKE`.
- Este modulo no lanza al buscar: sin archivo o con un indice corrupto
  devuelve lista vacia. Al construir, si un lote falla, la excepcion sube
  (el worker la registra y no reemplaza nada).

Worker: al arrancar construye el indice si no existe o si tiene mas de 24 h;
despues lo revisa cada 24 h (`WA_BUSQUEDA_CICLO_SEG`). Late cada ciclo con
`heartbeat("wa_indice_busqueda", ...)`, con o sin trabajo.

Variables de entorno:

    WA_BUSQUEDA_DB          ruta del SQLite (default /data/busqueda_archivos.db)
    WA_BUSQUEDA_CICLO_SEG   segundos entre revisiones (default 86400)
    WA_BUSQUEDA_LOTE        filas por lote al leer SQL Server (default 2000)

    python -m py_compile wa_indice_busqueda.py
    python -m unittest tests.test_wa_indice_busqueda -v
"""
import os
import re
import sqlite3
import time
from datetime import date, datetime

from tz_mx import TZ_MX, now_mx
from worker_heartbeat import heartbeat

WORKER = "wa_indice_busqueda"

RUTA_DEFECTO = "/data/busqueda_archivos.db"
LOTE_DEFECTO = 2000
LIMITE_DEFECTO = 5
LIMITE_MAX = 10
FRESCURA_HORAS = 24

CICLO_SEG = max(3600, int(os.environ.get("WA_BUSQUEDA_CICLO_SEG") or 86400))
LOTE = max(100, int(os.environ.get("WA_BUSQUEDA_LOTE") or LOTE_DEFECTO))

# Las pruebas del camino sin FTS lo apagan antes de construir.
FTS_ACTIVO = True

# `TOP (%s)` y no `TOP %s`: pymssql manda el parametro como texto y SQL Server
# pide parentesis para un TOP parametrizado. Se pagina por Id, nunca con OFFSET.
SQL_LOTE = """
    SELECT TOP (%s) Id, Nombre, RutaPadre, Extension, FechaModificado, Tamanio
    FROM HUB_FileIndex
    WHERE Id > %s AND EsCarpeta = 0
    ORDER BY Id
"""

SQL_ESQUEMA = """
    CREATE TABLE archivos (
        id INTEGER PRIMARY KEY,
        nombre TEXT,
        carpeta TEXT,
        extension TEXT,
        fecha TEXT,
        tamano INTEGER
    )
"""

SQL_FTS = "CREATE VIRTUAL TABLE archivos_fts USING fts5(nombre, carpeta)"

SQL_META = "CREATE TABLE meta (clave TEXT PRIMARY KEY, valor TEXT)"


# ─── Utilidades ──────────────────────────────────────────────────────────────

def _ruta(ruta=None):
    """Ruta del indice: la que se pide, la env o la de siempre."""
    return ruta or os.environ.get("WA_BUSQUEDA_DB") or RUTA_DEFECTO


def _conexion(conn):
    if conn is not None:
        return conn, False
    import eccsa_db
    return eccsa_db.get_connection(), True


def _texto(valor):
    return " ".join(str(valor or "").split())


def _fecha_iso(valor):
    """`datetime`/`date`/texto → `YYYY-MM-DD` (vacio si no se entiende)."""
    if isinstance(valor, datetime):
        return valor.date().isoformat()
    if isinstance(valor, date):
        return valor.isoformat()
    txt = str(valor or "").strip()
    if len(txt) >= 10 and txt[4] == "-" and txt[7] == "-":
        try:
            return date.fromisoformat(txt[:10]).isoformat()
        except ValueError:
            return ""
    return ""


def _entero(valor):
    try:
        return int(valor or 0)
    except (TypeError, ValueError):
        return 0


def _limite(valor):
    try:
        numero = int(valor)
    except (TypeError, ValueError):
        return LIMITE_DEFECTO
    return max(1, min(numero, LIMITE_MAX))


def _terminos(consulta):
    """Palabras de la consulta, sin signos: FTS no acepta `"`, `*` ni `-`."""
    return [t.lower() for t in re.findall(r"\w+", _texto(consulta), re.UNICODE)]


def _patron_like(texto):
    """Patron LIKE con `%`, `_` y `\\` del usuario escapados."""
    limpio = (texto.replace("\\", "\\\\").replace("%", "\\%")
              .replace("_", "\\_"))
    return f"%{limpio}%"


def _abrir_lectura(ruta):
    """Conexion de solo lectura: buscar nunca crea un archivo vacio."""
    return sqlite3.connect(f"file:{ruta}?mode=ro", uri=True)


def _hay_fts(con):
    fila = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' "
        "AND name = 'archivos_fts'").fetchone()
    return bool(fila)


# ─── Construccion ────────────────────────────────────────────────────────────

def _filas_lote(conn, lote, ultimo_id):
    cur = conn.cursor()
    try:
        cur.execute(SQL_LOTE, (lote, ultimo_id))
        return cur.fetchall() or []
    finally:
        try:
            cur.close()
        except Exception:
            pass


def _insertar(con, filas, usa_fts):
    registros = []
    for f in filas:
        registros.append((
            _entero(f[0]),
            _texto(f[1]),
            _texto(f[2]),
            _texto(f[3]),
            _fecha_iso(f[4]),
            _entero(f[5]),
        ))
    con.executemany(
        "INSERT INTO archivos (id, nombre, carpeta, extension, fecha, tamano) "
        "VALUES (?, ?, ?, ?, ?, ?)", registros)
    if usa_fts:
        con.executemany(
            "INSERT INTO archivos_fts (rowid, nombre, carpeta) VALUES (?, ?, ?)",
            [(r[0], r[1], r[2]) for r in registros])


def construir(conn=None, ruta=None, lote=None):
    """
    Reconstruye el indice desde `HUB_FileIndex` y devuelve las filas escritas.

    Si algo falla, la excepcion sube y el archivo anterior NO se toca: se
    trabaja sobre `<ruta>.tmp-<pid>` y solo un `os.replace` al final lo pone
    en su lugar.
    """
    destino = _ruta(ruta)
    tam_lote = max(1, int(lote or os.environ.get("WA_BUSQUEDA_LOTE")
                          or LOTE_DEFECTO))
    carpeta = os.path.dirname(os.path.abspath(destino))
    os.makedirs(carpeta, exist_ok=True)
    temporal = f"{destino}.tmp-{os.getpid()}"
    con_sql, propia = _conexion(conn)
    total = 0
    try:
        if os.path.exists(temporal):
            os.remove(temporal)
        con = sqlite3.connect(temporal)
        try:
            # El indice se reconstruye completo; no hace falta diario ni WAL.
            con.execute("PRAGMA journal_mode=OFF")
            con.execute("PRAGMA synchronous=OFF")
            con.execute(SQL_ESQUEMA)
            usa_fts = False
            if FTS_ACTIVO:
                try:
                    con.execute(SQL_FTS)
                    usa_fts = True
                except sqlite3.OperationalError as exc:
                    print(f"[wa_indice_busqueda] sin FTS5 ({exc}); se usa LIKE")

            ultimo_id = 0
            while True:
                filas = _filas_lote(con_sql, tam_lote, ultimo_id)
                if not filas:
                    break
                _insertar(con, filas, usa_fts)
                ultimo_id = _entero(filas[-1][0])
                total += len(filas)
                if len(filas) < tam_lote:
                    break

            con.execute("CREATE INDEX idx_archivos_nombre ON archivos (nombre)")
            con.execute(SQL_META)
            con.execute("INSERT INTO meta (clave, valor) VALUES (?, ?)",
                        ("generado", now_mx().isoformat(timespec="seconds")))
            con.execute("INSERT INTO meta (clave, valor) VALUES (?, ?)",
                        ("total", str(total)))
            con.commit()
        finally:
            con.close()
        os.replace(temporal, destino)
        return total
    except Exception:
        try:
            os.remove(temporal)
        except OSError:
            pass
        raise
    finally:
        if propia:
            try:
                con_sql.close()
            except Exception:
                pass


# ─── Busqueda ────────────────────────────────────────────────────────────────

def _buscar_fts(con, terminos, limite):
    consulta = " ".join(f'"{t}"*' for t in terminos)
    return con.execute(
        "SELECT a.nombre, a.carpeta, a.fecha, a.extension, a.tamano "
        "FROM archivos_fts JOIN archivos a ON a.id = archivos_fts.rowid "
        "WHERE archivos_fts MATCH ? "
        "ORDER BY a.fecha DESC, a.id DESC LIMIT ?",
        (consulta, limite)).fetchall()


def _buscar_like(con, texto, limite):
    patron = _patron_like(texto)
    return con.execute(
        "SELECT nombre, carpeta, fecha, extension, tamano FROM archivos "
        "WHERE nombre LIKE ? ESCAPE '\\' OR carpeta LIKE ? ESCAPE '\\' "
        "ORDER BY fecha DESC, id DESC LIMIT ?",
        (patron, patron, limite)).fetchall()


def buscar(consulta, limite=LIMITE_DEFECTO, ruta=None):
    """
    Archivos del indice local que se parecen a `consulta`.

    Nunca lanza: sin archivo, con un indice corrupto o con una consulta que
    no deja palabras, devuelve lista vacia.
    """
    texto = _texto(consulta)
    terminos = _terminos(texto)
    if not texto or not terminos:
        return []
    ruta_idx = _ruta(ruta)
    if not os.path.isfile(ruta_idx):
        return []
    tope = _limite(limite)
    try:
        con = _abrir_lectura(ruta_idx)
        try:
            if _hay_fts(con):
                filas = _buscar_fts(con, terminos, tope)
            else:
                filas = _buscar_like(con, texto, tope)
        finally:
            con.close()
    except Exception as exc:
        print(f"[wa_indice_busqueda] no se pudo buscar: {exc}")
        return []

    return [{
        "nombre": _texto(f[0]),
        "carpeta": _texto(f[1]),
        "fecha": _texto(f[2]),
        "extension": _texto(f[3]),
        "tamano": _entero(f[4]),
    } for f in filas]


def disponible(ruta=None):
    """True si el archivo del indice existe (aunque este vacio)."""
    return os.path.isfile(_ruta(ruta))


def estado(ruta=None):
    """`{disponible, total, generado}` para el panel."""
    ruta_idx = _ruta(ruta)
    if not os.path.isfile(ruta_idx):
        return {"disponible": False, "total": 0, "generado": None}
    total, generado = 0, None
    try:
        con = _abrir_lectura(ruta_idx)
        try:
            total = _entero(con.execute(
                "SELECT COUNT(*) FROM archivos").fetchone()[0])
            fila = con.execute(
                "SELECT valor FROM meta WHERE clave = 'generado'").fetchone()
            generado = fila[0] if fila else None
        finally:
            con.close()
    except Exception as exc:
        print(f"[wa_indice_busqueda] no se pudo leer el estado: {exc}")
    return {"disponible": True, "total": total, "generado": generado}


def horas_desde_generado(ruta=None):
    """Horas desde la ultima construccion (None si no hay indice o fecha)."""
    generado = estado(ruta).get("generado")
    if not generado:
        return None
    try:
        momento = datetime.fromisoformat(generado)
    except ValueError:
        return None
    if momento.tzinfo is not None:
        momento = momento.astimezone(TZ_MX).replace(tzinfo=None)
    return max(0.0, (now_mx() - momento).total_seconds() / 3600.0)


# ─── Worker ──────────────────────────────────────────────────────────────────

def _log(mensaje):
    print(f"[{now_mx():%Y-%m-%d %H:%M:%S}] {mensaje}")


def ciclo():
    """
    Reconstruye el indice si toca y devuelve `(detalle, total)`.

    No lanza: un fallo de SQL Server o de disco se registra y el ciclo sigue.
    """
    try:
        horas = horas_desde_generado()
        if horas is None or horas >= FRESCURA_HORAS:
            _log("construyendo indice local de archivos...")
            total = construir(lote=LOTE)
            _log(f"indice construido: {total} archivos")
            return f"indice reconstruido: {total} archivos", total
        return f"indice al dia ({horas:.1f} h)", 0
    except Exception as exc:
        _log(f"no se pudo construir el indice: {exc}")
        return f"error al construir: {exc}"[:300], 0


def _calentar():
    """
    Deja el indice en la cache del sistema tras un arranque.

    La primera busqueda en frio tarda ~10 s (203 MB en disco); las siguientes
    son instantaneas. El worker la paga al arrancar para que la persona no la
    espere en su primer mensaje.
    """
    try:
        buscar("manual", limite=1)
    except Exception as exc:
        _log(f"no se pudo precalentar el indice: {exc}")


def main():
    _log(f"worker del indice de archivos (ciclo {CICLO_SEG} s, lote {LOTE})")
    _calentar()
    while True:
        detalle, total = ciclo()
        if total:
            _calentar()
        heartbeat(WORKER, detail=detalle, count=total)
        time.sleep(CICLO_SEG)


if __name__ == "__main__":
    main()
