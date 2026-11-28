"""
wa_memoria.py — memoria corta del bot de WhatsApp
=================================================

El bot contesta mensaje por mensaje y sin memoria repite lo mismo o pierde el
hilo. Este módulo lee los últimos mensajes de ESE chat en
`HUB_WhatsappEntrante` y los entrega como contexto para el prompt.

Contrato:

    contexto(chat_id, limite=12, conn=None) -> list[dict]
    resumen(chat_id, limite=12, conn=None) -> str
    limpiar(dias=30, conn=None) -> int

- `contexto` devuelve `[{"dir": "IN"|"OUT", "texto": str, "fecha": ...}]` con
  los últimos `limite` mensajes del chat, en orden cronológico (viejo → nuevo).
  Los textos se recortan a 400 caracteres.
- `resumen` es una sola cadena «Usuario: … / Volt: …» lista para pegar en el
  prompt; "" si no hay nada.
- `limpiar` NO borra: cuenta los mensajes del chat con más de `dias` días, para
  que `wa_limpieza` decida la purga. Este módulo es de solo lectura.

Reglas:

- Nunca lanza: un fallo de base devuelve lista vacía, cadena vacía o 0, y lo
  deja en el log. Quedarse sin contexto es peor que contestar a ciegas.
- Solo del chat pedido: el filtro por `ChatId` va en el SQL, así que dos chats
  nunca se mezclan.
- Solo lectura: no hay INSERT, UPDATE, DELETE ni commit aquí.
- No sabe nada de IA: otro módulo arma el prompt con esto.

`conn=None` usa la conexión cacheada por hilo de `eccsa_db`, que NO se cierra
aquí; una conexión que pasa el llamador tampoco se cierra: es suya.

    python -m py_compile wa_memoria.py
    python -m unittest tests.test_wa_memoria -v
"""
from datetime import timedelta

from tz_mx import now_mx

LIMITE_DEFECTO = 12
MAX_TEXTO = 400             # caracteres por mensaje en el contexto
DIAS_DEFECTO = 30

# `TOP` y el filtro por chat en el mismo SELECT: el chat ajeno no se lee nunca.
# `ORDER BY Fecha DESC, Id DESC` y luego invertir: así dos mensajes del mismo
# segundo conservan el orden real y el resultado queda viejo → nuevo.
SQL_CONTEXTO = (
    "SELECT TOP (%s) ChatId, Direccion, Texto, Fecha "
    "FROM HUB_WhatsappEntrante "
    "WHERE ChatId = %s "
    "ORDER BY Fecha DESC, Id DESC"
)

# Solo cuenta. La purga real vive en wa_limpieza; aquí no se borra nada.
SQL_VIEJOS = (
    "SELECT COUNT(*) FROM HUB_WhatsappEntrante "
    "WHERE Fecha < %s"
)


def _log(mensaje):
    print(f"[wa_memoria] {mensaje}", flush=True)


def _entero(valor, defecto, minimo=0):
    """Entero >= `minimo`; el default si no se entiende."""
    try:
        numero = int(valor)
    except (TypeError, ValueError):
        return defecto
    return numero if numero >= minimo else defecto


def _conexion():
    """Conexión compartida del hilo (NO cerrar). Separada para poder doblarla."""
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


def _texto(valor):
    """Texto plano del mensaje, recortado a `MAX_TEXTO` caracteres."""
    texto = "" if valor is None else str(valor)
    return texto[:MAX_TEXTO]


def contexto(chat_id, limite=LIMITE_DEFECTO, conn=None):
    """
    Últimos `limite` mensajes del chat, en orden cronológico.

    Devuelve `[]` si el chat no existe, no tiene mensajes, `limite` no es
    válido o la base falla. Nunca lanza.
    """
    chat = str(chat_id or "").strip()
    if not chat:
        return []
    tope = _entero(limite, LIMITE_DEFECTO)
    if tope <= 0:
        return []

    try:
        if conn is None:
            conn = _conexion()
        filas = _filas(conn, SQL_CONTEXTO, (tope, chat))
    except Exception as exc:
        _log(f"no se pudo leer el contexto de {chat}: {exc}")
        return []

    mensajes = []
    for fila in reversed(list(filas)):
        direccion = str(fila[1] or "").strip().upper() if len(fila) > 1 else ""
        mensajes.append({
            "dir": "OUT" if direccion == "OUT" else "IN",
            "texto": _texto(fila[2] if len(fila) > 2 else ""),
            "fecha": fila[3] if len(fila) > 3 else None,
        })
    return mensajes


def resumen(chat_id, limite=LIMITE_DEFECTO, conn=None):
    """
    Cadena «Usuario: … / Volt: …» con el contexto del chat, o "".

    Los mensajes sin texto se omiten: no aportan al hilo y ensucian el prompt.
    """
    partes = []
    for mensaje in contexto(chat_id, limite=limite, conn=conn):
        texto = " ".join(str(mensaje.get("texto") or "").split())
        if not texto:
            continue
        quien = "Volt" if mensaje.get("dir") == "OUT" else "Usuario"
        partes.append(f"{quien}: {texto}")
    return " / ".join(partes)


def limpiar(dias=DIAS_DEFECTO, conn=None):
    """
    Cuántos mensajes ya rebasan `dias` días (candidatos a purga). Solo lee.

    No borra nada: la purga es de `wa_limpieza`. Devuelve 0 si la base falla o
    si `dias` no se entiende.
    """
    tope = _entero(dias, DIAS_DEFECTO)
    try:
        corte = now_mx() - timedelta(days=tope)
        if conn is None:
            conn = _conexion()
        filas = _filas(conn, SQL_VIEJOS, (corte,))
    except Exception as exc:
        _log(f"no se pudo contar lo viejo: {exc}")
        return 0

    fila = filas[0] if filas else None
    try:
        return max(0, int(fila[0] or 0)) if fila else 0
    except (TypeError, ValueError):
        return 0
