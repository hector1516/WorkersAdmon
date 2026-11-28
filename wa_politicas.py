"""
Politicas de privacidad del bot de WhatsApp
===========================================

Quien puede ver que. Los ids son `HUB_Users.Id` y las listas viven en
`HUB_Config`, para cambiarlas sin desplegar:

  · `wa_bot_admins`       administradores del bot (Oscar, Rosy, Priscila y
                          Hector por omision).
  · `wa_bot_vales_otros`  quienes pueden preguntar por los vales de OTRA
                          persona. Entre ingenieros no se comparte: por
                          omision son los mismos admins.
  · `wa_bot_cotizaciones` quienes ven el modulo de cotizaciones de materiales
                          (la lista ya existente, sin cambios).

Los telefonos del personal son publicos para todos los registrados: no se
gobiernan aqui.

Contrato:

    es_admin(usuario_id, conn=None) -> bool
    puede_ver_vales_de(usuario_id, conn=None) -> bool
    puede_ver_cotizaciones(usuario_id, conn=None) -> bool

- `conn=None` usa `eccsa_db.get_connection()` (base del HUB); los tests pasan
  una conexion falsa.
- Si la clave no existe, viene vacia o esta rota, manda el valor por defecto.
  Si la base falla, tambien: el bot nunca se queda mudo por una politica.

    python -m unittest tests.test_wa_politicas -v
"""
import json

CLAVE_ADMINS = "wa_bot_admins"
CLAVE_VALES_OTROS = "wa_bot_vales_otros"
CLAVE_COTIZACIONES = "wa_bot_cotizaciones"

# Oscar, Rosy, Priscila y Hector.
ADMINS_DEFECTO = (10, 11, 4, 2)

# La lista que ya existia en `wa_consultas`; se mantiene igual.
COTIZACIONES_DEFECTO = (11, 4, 2, 9, 3, 10)

SQL_CONFIG = "SELECT Valor FROM HUB_Config WHERE Clave = %s"


def _leer(clave, conn):
    """Valor crudo de la clave, o None si no existe."""
    if conn is None:
        import eccsa_db
        conn = eccsa_db.get_connection()

    cur = conn.cursor()
    try:
        cur.execute(SQL_CONFIG, (clave,))
        fila = cur.fetchone()
    finally:
        try:
            cur.close()
        except Exception:
            pass

    if not fila:
        return None
    texto = str(fila[0] or "").strip()
    return texto or None


def _ids(clave, conn=None):
    """
    Lista de ids de la clave, o None si falta o esta rota (para que el que
    llama decida el respaldo).
    """
    try:
        valor = _leer(clave, conn)
    except Exception as exc:
        print(f"[wa_politicas] no se pudo leer {clave}: {exc}")
        return None
    if not valor:
        return None
    try:
        datos = json.loads(valor)
    except (TypeError, ValueError):
        return None
    if not isinstance(datos, list):
        return None

    ids = set()
    for dato in datos:
        try:
            ids.add(int(dato))
        except (TypeError, ValueError):
            continue
    return ids or None


def _propio(usuario_id):
    """Id entero y positivo, o None (un telefono o un texto no es un usuario)."""
    try:
        numero = int(usuario_id)
    except (TypeError, ValueError):
        return None
    return numero if numero > 0 else None


def es_admin(usuario_id, conn=None):
    """True si el usuario esta en `wa_bot_admins`."""
    propio = _propio(usuario_id)
    if propio is None:
        return False
    ids = _ids(CLAVE_ADMINS, conn)
    if ids is None:
        ids = set(ADMINS_DEFECTO)
    return propio in ids


def puede_ver_vales_de(usuario_id, conn=None):
    """
    True si puede preguntar por los vales de otra persona.

    Si `wa_bot_vales_otros` no esta configurada, valen los admins: el dueno
    definio que solo ellos ven los vales ajenos.
    """
    propio = _propio(usuario_id)
    if propio is None:
        return False
    ids = _ids(CLAVE_VALES_OTROS, conn)
    if ids is None:
        ids = _ids(CLAVE_ADMINS, conn)
    if ids is None:
        ids = set(ADMINS_DEFECTO)
    return propio in ids


def puede_ver_cotizaciones(usuario_id, conn=None):
    """True si el usuario esta en `wa_bot_cotizaciones`."""
    propio = _propio(usuario_id)
    if propio is None:
        return False
    ids = _ids(CLAVE_COTIZACIONES, conn)
    if ids is None:
        ids = set(COTIZACIONES_DEFECTO)
    return propio in ids
