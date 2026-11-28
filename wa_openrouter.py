"""
wa_openrouter.py — respaldo de IA en OpenRouter (modelos gratuitos)
===================================================================

Segundo proveedor del bot, después de Gemini. Usa la API compatible con
OpenAI (`/chat/completions`) y, por omisión, el modelo `openrouter/free`, que
reparte cada solicitud entre modelos gratuitos: OpenRouter devuelve en
`model` cuál contestó y cobra 0.

`openrouter/auto` NO sirve para esto: su catálogo incluye modelos pagados.
Para garantizar costo cero hay que usar `openrouter/free` o un slug que
termine en `:free`.

Configuración en `HUB_Config` (nunca en el repo):

    openrouter_activo   "1" prende el respaldo
    openrouter_api_key  clave de OpenRouter
    openrouter_model    "openrouter/free" por omisión

Contrato:

    disponible(conn=None) -> bool
    responder(sistema, texto, conn=None, timeout=12) -> str   (lanza si falla)

`responder` lanza `OpenRouterError` ante cualquier fallo; el llamador decide
seguir con el texto original. Un fallo deja el proveedor en pausa 10 minutos
para no pagar la espera en cada mensaje.

    python -m unittest tests.test_wa_openrouter -v
"""
import json
import time
import urllib.error
import urllib.request

BASE = "https://openrouter.ai/api/v1"
MODELO_DEFECTO = "openrouter/free"
PAUSA_SEG = 600
TIMEOUT_DEFECTO = 12
MAX_TOKENS = 400

_sin_openrouter_hasta = 0.0
_cache = {"ts": 0.0, "valor": None}
_db_lista = None


class OpenRouterError(Exception):
    """Fallo del proveedor: cuota, red, respuesta vacía o clave inválida."""


def _log(mensaje):
    print(f"[wa_openrouter] {mensaje}", flush=True)


def _db_configurada():
    """False sin credenciales (pruebas): no se intenta conectar a SQL Server."""
    global _db_lista
    if _db_lista is None:
        try:
            import config_db
            cfg = config_db.load_db_config() or {}
            _db_lista = bool(str(cfg.get("password") or "").strip())
        except Exception:
            _db_lista = False
    return _db_lista


def _leer_config(conn=None):
    """`(activo, api_key, modelo)` de HUB_Config, con 60 s de cache."""
    if conn is None and not _db_configurada():
        return (False, "", MODELO_DEFECTO)
    ahora = time.monotonic()
    if _cache["valor"] is not None and ahora - _cache["ts"] < 60:
        return _cache["valor"]

    valores = {}
    try:
        import eccsa_db
        conexion = conn if conn is not None else eccsa_db.get_connection()
        cur = conexion.cursor()
        try:
            cur.execute(
                "SELECT Clave, Valor FROM HUB_Config WHERE Clave IN "
                "('openrouter_activo', 'openrouter_api_key', 'openrouter_model')")
            for clave, valor in cur.fetchall() or []:
                valores[str(clave)] = str(valor or "").strip()
        finally:
            try:
                cur.close()
            except Exception:
                pass
    except Exception as exc:
        _log(f"no se pudo leer HUB_Config: {exc}")

    activo = str(valores.get("openrouter_activo") or "1").lower() not in (
        "0", "false", "no", "off", "apagado")
    resultado = (activo,
                 valores.get("openrouter_api_key") or "",
                 valores.get("openrouter_model") or MODELO_DEFECTO)
    _cache["valor"] = resultado
    _cache["ts"] = ahora
    return resultado


def disponible(conn=None):
    """True si el respaldo está prendido, con clave, y no está en pausa."""
    if time.monotonic() < _sin_openrouter_hasta:
        return False
    activo, clave, modelo = _leer_config(conn)
    return bool(activo and clave and modelo)


def _pausar(motivo):
    global _sin_openrouter_hasta
    _sin_openrouter_hasta = time.monotonic() + PAUSA_SEG
    _log(f"en pausa {PAUSA_SEG} s: {motivo}")


def _pedir(cuerpo, clave, timeout):
    peticion = urllib.request.Request(
        BASE + "/chat/completions",
        data=json.dumps(cuerpo).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + clave,
            "Content-Type": "application/json",
            "HTTP-Referer": "https://ecc-sa.com.mx",
            "X-Title": "ECCSA Volt",
        })
    with urllib.request.urlopen(peticion, timeout=timeout) as respuesta:
        return json.load(respuesta)


def responder(sistema, texto, conn=None, timeout=TIMEOUT_DEFECTO):
    """
    Contesta con `openrouter/free`. Devuelve el texto; lanza si no hay.

    Un fallo deja el proveedor en pausa 10 minutos. El llamador manda el texto
    original si esto lanza, así que el bot nunca se queda callado.
    """
    if not disponible(conn):
        raise OpenRouterError("sin clave, apagado o en pausa")
    _, clave, modelo = _leer_config(conn)
    cuerpo = {
        "model": modelo,
        "messages": [
            {"role": "system", "content": str(sistema or "")},
            {"role": "user", "content": str(texto or "")},
        ],
        "temperature": 0.3,
        "max_tokens": MAX_TOKENS,
    }
    try:
        datos = _pedir(cuerpo, clave, timeout)
        eleccion = (datos.get("choices") or [{}])[0]
        contenido = str((eleccion.get("message") or {}).get("content") or "").strip()
        if not contenido:
            raise OpenRouterError("respuesta vacía")
        return contenido
    except Exception as exc:
        detalle = exc
        if isinstance(exc, urllib.error.HTTPError):
            try:
                cuerpo_error = exc.read().decode("utf-8", "replace")
                detalle = f"HTTP {exc.code}: {cuerpo_error[:160]}"
            except Exception:
                detalle = f"HTTP {exc.code}"
        _pausar(detalle)
        raise OpenRouterError(str(detalle)) from exc
