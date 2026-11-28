"""
wa_ia_uso.py — contador y tope diario de las llamadas a IA
==========================================================

Toda llamada real a un proveedor de IA del bot pasa por aquí:

    redaccion  — pulir una respuesta
    pregunta   — contestar algo que las reglas no cubren
    ocr        — leer el folio y la estación de un ticket

`HUB_IaUso` guarda una fila por llamada. `HUB_Config.ia_max_dia` pone el tope
del día: al alcanzarlo, `puede()` devuelve False y el bot sigue con sus reglas.
No se apaga nada ni se cae: solo deja de gastar IA hasta el día siguiente.

El contador se guarda en memoria y se refresca contra la base cada 60 s; así
no se consulta SQL Server en cada mensaje. Si la base falla, **se permite** la
llamada: es peor dejar al bot mudo que gastar unas cuantas de más.

    python -m unittest tests.test_wa_ia_uso -v
"""
import threading
import time
from datetime import datetime

from tz_mx import now_mx

CLAVE_MAX = "ia_max_dia"
MAX_DEFECTO = 250
TTL = 60
MOTIVOS = ("redaccion", "pregunta", "ocr")
PROVEEDORES = ("gemini", "openrouter")

_lock = threading.Lock()
_cache = {"fecha": None, "usado": 0, "ts": 0.0}
_max_cache = {"valor": None, "ts": 0.0}
_db_lista = None


def _db_configurada():
    """False sin credenciales (pruebas o equipo sin secretos): no se toca SQL."""
    global _db_lista
    if _db_lista is None:
        try:
            import config_db
            cfg = config_db.load_db_config() or {}
            _db_lista = bool(str(cfg.get("password") or "").strip())
        except Exception:
            _db_lista = False
    return _db_lista


def _log(mensaje):
    print(f"[wa_ia_uso] {mensaje}", flush=True)


def _conexion(conn):
    if conn is not None:
        return conn
    import eccsa_db
    return eccsa_db.get_connection()


def _hoy():
    return now_mx().date()


def _maximo(conn=None):
    """Tope diario de HUB_Config, con 60 s de cache."""
    if conn is None and not _db_configurada():
        return MAX_DEFECTO
    ahora = time.monotonic()
    if _max_cache["valor"] is not None and ahora - _max_cache["ts"] < TTL:
        return _max_cache["valor"]
    valor = MAX_DEFECTO
    try:
        conexion = _conexion(conn)
        cur = conexion.cursor()
        try:
            cur.execute("SELECT Valor FROM HUB_Config WHERE Clave = %s",
                        (CLAVE_MAX,))
            fila = cur.fetchone()
            if fila and str(fila[0] or "").strip():
                valor = max(1, int(float(str(fila[0]).strip())))
        finally:
            try:
                cur.close()
            except Exception:
                pass
    except Exception as exc:
        _log(f"sin tope configurado, se usa {MAX_DEFECTO}: {exc}")
    _max_cache["valor"] = valor
    _max_cache["ts"] = ahora
    return valor


def _contar(conn=None):
    """Llamadas de hoy, directo de la base."""
    inicio = datetime.combine(_hoy(), datetime.min.time())
    conexion = _conexion(conn)
    cur = conexion.cursor()
    try:
        cur.execute("SELECT COUNT(*) FROM HUB_IaUso WHERE Fecha >= %s", (inicio,))
        return int((cur.fetchone() or [0])[0] or 0)
    finally:
        try:
            cur.close()
        except Exception:
            pass


def estado(conn=None):
    """`{llamadas, maximo, restante, fecha}` con el contador de hoy."""
    if conn is None and not _db_configurada():
        hoy = _hoy()
        return {"llamadas": 0, "maximo": MAX_DEFECTO,
                "restante": MAX_DEFECTO, "fecha": hoy.isoformat()}
    with _lock:
        ahora = time.monotonic()
        hoy = _hoy()
        if (_cache["fecha"] != hoy or ahora - _cache["ts"] >= TTL):
            try:
                _cache["usado"] = _contar(conn)
                _cache["fecha"] = hoy
                _cache["ts"] = ahora
            except Exception as exc:
                _log(f"no se pudo contar el uso de IA: {exc}")
                if _cache["fecha"] != hoy:
                    _cache["usado"] = 0
                    _cache["fecha"] = hoy
                    _cache["ts"] = ahora
        maximo = _maximo(conn)
        usado = int(_cache["usado"])
        return {"llamadas": usado, "maximo": maximo,
                "restante": max(0, maximo - usado), "fecha": hoy.isoformat()}


def puede(conn=None):
    """True si todavía se puede llamar a la IA hoy."""
    try:
        datos = estado(conn)
        return datos["llamadas"] < datos["maximo"]
    except Exception as exc:
        _log(f"sin contador, se permite la llamada: {exc}")
        return True


def registrar(proveedor, motivo="", id_usuario=None, ok=True, conn=None):
    """Apunta una llamada real. Nunca lanza; si falla, no bloquea el bot."""
    if conn is None and not _db_configurada():
        return False
    proveedor = str(proveedor or "gemini").strip().lower()[:30]
    motivo = str(motivo or "").strip().lower()[:40]
    try:
        usuario = int(id_usuario) if id_usuario not in (None, "") else None
    except (TypeError, ValueError):
        usuario = None
    try:
        conexion = _conexion(conn)
        cur = conexion.cursor()
        try:
            cur.execute(
                "INSERT INTO HUB_IaUso (Fecha, Proveedor, Motivo, IdUsuario, Ok) "
                "VALUES (%s, %s, %s, %s, %s)",
                (now_mx(), proveedor, motivo, usuario, 1 if ok else 0))
        finally:
            try:
                cur.close()
            except Exception:
                pass
        conexion.commit()
        with _lock:
            if _cache["fecha"] == _hoy():
                _cache["usado"] = int(_cache["usado"]) + 1
        return True
    except Exception as exc:
        _log(f"no se pudo registrar la llamada: {exc}")
        return False


def resumen(conn=None):
    """Totales de hoy y desglose por proveedor y motivo, para el panel."""
    datos = estado(conn)
    por_proveedor, por_motivo = [], []
    if conn is None and not _db_configurada():
        datos["por_proveedor"] = []
        datos["por_motivo"] = []
        return datos
    try:
        inicio = datetime.combine(_hoy(), datetime.min.time())
        conexion = _conexion(conn)
        with conexion.cursor(as_dict=True) as cur:
            cur.execute(
                "SELECT Proveedor, COUNT(*) AS Total FROM HUB_IaUso "
                "WHERE Fecha >= %s GROUP BY Proveedor ORDER BY COUNT(*) DESC",
                (inicio,))
            por_proveedor = [
                {"proveedor": str(f.get("Proveedor") or ""),
                 "total": int(f.get("Total") or 0)}
                for f in cur.fetchall() or []]
            cur.execute(
                "SELECT Motivo, COUNT(*) AS Total FROM HUB_IaUso "
                "WHERE Fecha >= %s GROUP BY Motivo ORDER BY COUNT(*) DESC",
                (inicio,))
            por_motivo = [
                {"motivo": str(f.get("Motivo") or "sin motivo"),
                 "total": int(f.get("Total") or 0)}
                for f in cur.fetchall() or []]
    except Exception as exc:
        _log(f"no se pudo armar el resumen: {exc}")
    datos["por_proveedor"] = por_proveedor
    datos["por_motivo"] = por_motivo
    return datos


__all__ = ["puede", "registrar", "estado", "resumen", "MOTIVOS", "PROVEEDORES"]
