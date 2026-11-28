"""
Busqueda de archivos del repositorio para el bot de WhatsApp
============================================================

`buscar(usuario_id, consulta, limite=5, conn=None)` devuelve los archivos del
repositorio que se parecen a `consulta` en el nombre o en la carpeta.

**La busqueda NO toca SQL Server.** `HUB_FileIndex` (562 mil filas) se cuelga
en `ECCSA_Admon` (sin RAM, sin full-text), asi que el indice vive en SQLite
dentro del contenedor (`wa_indice_busqueda.py`, `/data/busqueda_archivos.db`)
y lo reconstruye el worker `wa_indice_busqueda`. El parametro `conn` se
mantiene por compatibilidad con el llamador, pero ya no se usa.

Contrato:

    buscar(usuario_id, consulta, limite=5, conn=None) -> list[dict]

- Solo personal registrado: el llamador ya valida el telefono, aqui se exige
  un `usuario_id` entero y positivo. Con 0, None o un texto no se consulta.
- Se busca en el indice local, del mas reciente al mas viejo, y como maximo
  `limite` resultados (1..10). Una consulta de menos de 3 caracteres devuelve
  lista vacia: con una o dos letras el indice arrastra medio repositorio.
- Cada resultado es `{nombre, carpeta, fecha, extension, tamano}`.
  `carpeta` es `RutaPadre` y NUNCA se devuelve `RutaCompleta`: el bot no debe
  repartir la ruta del servidor. `fecha` viene corta («12 nov»); si el archivo
  es de otro anio, lleva el anio.
- Si el indice no existe o esta roto, devuelve lista vacia y lo registra. Este
  modulo nunca lanza: el bot prefiere decir que no encontro nada antes que
  quedarse callado.

    python -m unittest tests.test_wa_archivos -v
"""
from datetime import date, datetime

from tz_mx import now_mx

LARGO_CONSULTA = 100
MIN_CONSULTA = 3
LIMITE_MAX = 10
LIMITE_DEFECTO = 5

MESES = ("ene", "feb", "mar", "abr", "may", "jun",
         "jul", "ago", "sep", "oct", "nov", "dic")


# ─── Utilidades ──────────────────────────────────────────────────────────────

def _propio(usuario_id):
    """Id entero y positivo, o None (un telefono o un texto no es usuario)."""
    try:
        numero = int(usuario_id)
    except (TypeError, ValueError):
        return None
    return numero if numero > 0 else None


def _texto(valor, largo=None):
    """Cadena limpia (espacios colapsados) y, si se pide, recortada."""
    txt = " ".join(str(valor or "").split())
    if largo is not None and len(txt) > largo:
        return txt[:largo - 1].rstrip() + "…"
    return txt


def _limite(valor):
    try:
        numero = int(valor)
    except (TypeError, ValueError):
        return LIMITE_DEFECTO
    return max(1, min(numero, LIMITE_MAX))


def _fecha(valor, ahora=None):
    """Fecha corta de WhatsApp («12 nov»); con anio si no es el actual."""
    if isinstance(valor, datetime):
        valor = valor.date()
    elif isinstance(valor, str) and len(valor) >= 10 and valor[4] == "-":
        try:
            valor = date.fromisoformat(valor[:10])
        except ValueError:
            valor = None
    if isinstance(valor, date):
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
    Archivos del repositorio que se parecen a `consulta` (indice local).

    `conn` se acepta por compatibilidad con el llamador y no se usa: la
    consulta va contra SQLite, nunca contra SQL Server. Nunca lanza: ante
    cualquier error devuelve una lista vacia, porque el bot prefiere decir
    "no encontre nada" que quedarse callado o caerse.
    """
    if _propio(usuario_id) is None:
        return []
    consulta = _texto(consulta, LARGO_CONSULTA)
    if len(consulta) < MIN_CONSULTA:
        return []

    try:
        import wa_indice_busqueda
        filas = wa_indice_busqueda.buscar(consulta, limite=_limite(limite))
    except Exception as exc:
        print(f"[wa_archivos] no se pudo buscar en el indice local: {exc}")
        return []

    ahora = now_mx()
    return [{
        "nombre": _texto(f.get("nombre")),
        "carpeta": _texto(f.get("carpeta")),
        "fecha": _fecha(f.get("fecha"), ahora),
        "extension": _texto(f.get("extension")),
        "tamano": _tamanio(f.get("tamano")),
    } for f in filas]
