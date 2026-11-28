"""
Herramientas de solo lectura para la IA de respaldo del bot de WhatsApp
=======================================================================

`wa_ia` deja que el modelo decida QUE consultar, pero el modelo **no escribe
SQL**: elige entre estas funciones cerradas y recibe texto ya formateado. Cada
una devuelve una o dos frases listas para pegar en la respuesta, y **nunca
lanza**: si la base falla, devuelve un texto neutro ("no pude consultar eso").

Catalogo (lo que ve el modelo, en `ESPECIFICACIONES`):

    mis_vales()                        vales propios pendientes de comprobante
    mis_reportes()                     ultimos reportes de servicio propios
    mis_tickets()                      ultimos tickets de OxxoGas propios
    mis_kilometros()                   kilometros propios del mes en curso
    vales_de(nombre_usuario)           vales de OTRA persona (con permiso)
    presencia_de(nombre_usuario)       ultima deteccion en la red de la oficina
    telefono_de(nombre_usuario)        telefono publico del personal
    quien_lleva(tema)                  a quien canalizar un tema
    cotizaciones_recientes()           lista de cotizaciones (con permiso)
    cotizacion_por_folio(folio)        una cotizacion (con permiso)

Reglas:

  · Los datos propios y las cotizaciones salen de `wa_consultas`: misma
    definicion, mismos numeros, un solo lugar que mantener.
  · Los vales ajenos y las cotizaciones pasan por `wa_politicas` ANTES de
    consultar. Sin permiso se responde neutro y no se toca la base de datos
    del otro.
  · La presencia sale de `wa_presencia` y se cita la fuente y la hora. Nunca
    se dice "no esta" desde una base caida: sin dato, se dice que no hay dato.
  · El telefono del personal es publico (lo decidio la empresa); la vida
    privada no la toca ninguna herramienta.
  · `quien_lleva` lee `HUB_Config.wa_bot_rutas`; si la clave no existe usa el
    reparto por defecto del bot (`wa_bot.RUTAS_DEFECTO`, import perezoso para
    no crear un ciclo de imports).

Contrato:

    ejecutar(nombre, argumentos=None, persona=None, conn=None) -> str

- `persona` es el dict de quien escribe (`{"id", "nombre", "telefono"}`), como
  lo arma `wa_bot._identificar`. Sin `id` no hay datos propios que dar.
- `conn=None` usa `eccsa_db.get_connection()` (cacheada por hilo, NO se
  cierra aqui); los tests pasan una conexion falsa.
- `argumentos` son SOLO los que el modelo puede mandar (nombre_usuario, tema,
  folio). Cualquier otro nombre se ignora: no hay SQL libre.

    python -m py_compile wa_herramientas.py
    python -m unittest tests.test_wa_herramientas -v
"""
import json
import re
import unicodedata
from datetime import timedelta

from tz_mx import now_mx

MENSAJE_ERROR = "No pude consultar eso en este momento."
MENSAJE_SIN_PERMISO = "No puedo compartir esa información."
MENSAJE_SIN_PERSONA = "No puedo hacer esa consulta."
MENSAJE_NO_LE_CONOZCO = "No tengo registrado a nadie con ese nombre."

# Un texto mas largo que esto no cabe comodo en un mensaje de WhatsApp.
MAX_TEXTO = 900

MESES = ("ene", "feb", "mar", "abr", "may", "jun",
         "jul", "ago", "sep", "oct", "nov", "dic")

SQL_PERSONAL = (
    "SELECT u.Id, u.Nombre, w.Telefono "
    "FROM HUB_UsuariosWhatsapp w "
    "JOIN HUB_Users u ON u.Id = w.IdUsuario "
    "WHERE w.Activo = 1"
)

SQL_RUTAS = "SELECT Valor FROM HUB_Config WHERE Clave = %s"

CLAVE_RUTAS = "wa_bot_rutas"

_FOLIO_RE = re.compile(r"^[A-Z0-9\-]{1,16}")


# ─── Especificaciones para el modelo ─────────────────────────────────────────

ESPECIFICACIONES = (
    {
        "name": "mis_vales",
        "description": "Vales de gasolina propios pendientes de comprobante.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "mis_reportes",
        "description": "Ultimos reportes de servicio propios.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "mis_tickets",
        "description": "Ultimos tickets de OxxoGas propios.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "mis_kilometros",
        "description": "Kilometros recorridos propios en el mes en curso.",
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "vales_de",
        "description": ("Vales pendientes de comprobante de OTRA persona del "
                        "equipo. Solo si quien pregunta tiene permiso."),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "nombre_usuario": {
                    "type": "STRING",
                    "description": "Nombre de la persona (nombre o nombre de pila).",
                },
            },
            "required": ["nombre_usuario"],
        },
    },
    {
        "name": "presencia_de",
        "description": ("Ultima deteccion en la red de la oficina de una "
                        "persona del equipo, con fuente y hora."),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "nombre_usuario": {
                    "type": "STRING",
                    "description": "Nombre de la persona.",
                },
            },
            "required": ["nombre_usuario"],
        },
    },
    {
        "name": "telefono_de",
        "description": "Telefono publico de una persona del equipo.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "nombre_usuario": {
                    "type": "STRING",
                    "description": "Nombre de la persona.",
                },
            },
            "required": ["nombre_usuario"],
        },
    },
    {
        "name": "quien_lleva",
        "description": "A quien canalizar un tema (ventas, facturas, vales...).",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "tema": {
                    "type": "STRING",
                    "description": "Tema de la pregunta: facturas, cobranza, "
                                   "sistemas, automoviles, ventas, reportes.",
                },
            },
            "required": ["tema"],
        },
    },
    {
        "name": "cotizaciones_recientes",
        "description": ("Ultimas cotizaciones de materiales. Solo si quien "
                        "pregunta esta en la lista autorizada."),
        "parameters": {"type": "OBJECT", "properties": {}},
    },
    {
        "name": "cotizacion_por_folio",
        "description": ("Una cotizacion de materiales por folio. Solo si quien "
                        "pregunta esta en la lista autorizada."),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "folio": {
                    "type": "STRING",
                    "description": "Numero de folio de la cotizacion.",
                },
            },
            "required": ["folio"],
        },
    },
)


# ─── Utilidades ──────────────────────────────────────────────────────────────

def _log(mensaje):
    print(f"[wa_herramientas] {mensaje}", flush=True)


def _normalizar(texto):
    """Minusculas, sin acentos y con espacios colapsados."""
    txt = unicodedata.normalize("NFD", str(texto or ""))
    txt = "".join(c for c in txt if unicodedata.category(c) != "Mn")
    return " ".join(txt.lower().split())


def _corto(texto):
    """Recorta a `MAX_TEXTO` sin partir una palabra a la mitad."""
    texto = " ".join(str(texto or "").split())
    if len(texto) <= MAX_TEXTO:
        return texto
    return texto[:MAX_TEXTO - 1].rstrip() + "…"


def _conexion(conn):
    """Conexion a usar; la compartida del hilo NO se cierra aqui."""
    if conn is not None:
        return conn
    import eccsa_db
    return eccsa_db.get_connection()


def _propio(persona):
    """Id entero y positivo de quien escribe, o None."""
    if not isinstance(persona, dict):
        return None
    try:
        numero = int(persona.get("id"))
    except (TypeError, ValueError):
        return None
    return numero if numero > 0 else None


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


def _una(conn, sql, params):
    cur = conn.cursor()
    try:
        cur.execute(sql, params)
        return cur.fetchone()
    finally:
        try:
            cur.close()
        except Exception:
            pass


def _fecha(valor):
    """Fecha corta en espanol: «26 nov 2026»."""
    if hasattr(valor, "day"):
        return f"{valor.day} {MESES[valor.month - 1]} {valor.year}"
    return "sin fecha"


def _cuando(valor):
    """Cuando fue una deteccion: «hoy a las 10:15», «ayer a las 18:03»..."""
    if not hasattr(valor, "hour"):
        return "sin fecha"
    ahora = now_mx()
    dia = valor.date() if hasattr(valor, "date") else None
    hora = f"{valor.hour:02d}:{valor.minute:02d}"
    if dia == ahora.date():
        return f"hoy a las {hora}"
    if dia == (ahora - timedelta(days=1)).date():
        return f"ayer a las {hora}"
    return f"el {_fecha(valor)} a las {hora}"


def _personal(conn):
    """Directorio publico del personal con WhatsApp activo."""
    directorio = []
    for fila in _filas(conn, SQL_PERSONAL, ()):
        try:
            directorio.append({
                "id": int(fila[0]),
                "nombre": str(fila[1] or "").strip(),
                "telefono": str(fila[2] or "").strip(),
            })
        except (TypeError, ValueError, IndexError):
            continue
    return directorio


def _buscar(nombre, conn, directorio=None):
    """
    Persona del directorio por nombre completo, nombre de pila o inicio del
    nombre. Si el nombre es ambiguo devuelve None: adivinar seria dar los datos
    de otra persona.
    """
    buscado = _normalizar(nombre)
    if not buscado:
        return None
    if directorio is None:
        directorio = _personal(conn)

    for persona in directorio:
        if _normalizar(persona["nombre"]) == buscado:
            return persona

    candidatos = []
    for persona in directorio:
        completo = _normalizar(persona["nombre"])
        pila = completo.split(" ")[0] if completo else ""
        if pila == buscado or completo.startswith(buscado + " "):
            candidatos.append(persona)
    return candidatos[0] if len(candidatos) == 1 else None


def _nombre(persona):
    if not isinstance(persona, dict):
        return ""
    return str(persona.get("nombre") or "").strip()


# ─── Datos propios ───────────────────────────────────────────────────────────

def _propio_texto(persona, consulta, conn):
    """
    Reusa `wa_consultas`: la misma definicion de vales, reportes, tickets y
    kilometros que el bot determinista. Aqui no hay SQL nuevo.
    """
    propio = _propio(persona)
    if propio is None:
        return MENSAJE_SIN_PERSONA
    import wa_consultas
    texto = wa_consultas.responder(consulta, propio, conn=conn)
    return _corto(texto or MENSAJE_ERROR)


def mis_vales(persona, conn=None):
    """Vales propios pendientes de comprobante."""
    try:
        return _propio_texto(persona, "mis vales", _conexion(conn))
    except Exception as exc:
        _log(f"mis_vales: {exc}")
        return MENSAJE_ERROR


def mis_reportes(persona, conn=None):
    """Ultimos reportes de servicio propios."""
    try:
        return _propio_texto(persona, "mis reportes", _conexion(conn))
    except Exception as exc:
        _log(f"mis_reportes: {exc}")
        return MENSAJE_ERROR


def mis_tickets(persona, conn=None):
    """Ultimos tickets de OxxoGas propios."""
    try:
        return _propio_texto(persona, "mis tickets", _conexion(conn))
    except Exception as exc:
        _log(f"mis_tickets: {exc}")
        return MENSAJE_ERROR


def mis_kilometros(persona, conn=None):
    """Kilometros propios del mes en curso."""
    try:
        return _propio_texto(persona, "mis kilometros", _conexion(conn))
    except Exception as exc:
        _log(f"mis_kilometros: {exc}")
        return MENSAJE_ERROR


# ─── Otra persona ────────────────────────────────────────────────────────────

def vales_de(nombre_usuario, persona, conn=None):
    """
    Vales de otra persona. Exige `wa_politicas.puede_ver_vales_de`; sin
    permiso no se consulta nada del otro.
    """
    try:
        propio = _propio(persona)
        if propio is None:
            return MENSAJE_SIN_PERSONA
        conn = _conexion(conn)
        import wa_politicas
        if not wa_politicas.puede_ver_vales_de(propio, conn=conn):
            return MENSAJE_SIN_PERMISO

        otro = _buscar(nombre_usuario, conn)
        if otro is None:
            return MENSAJE_NO_LE_CONOZCO
        if otro["id"] == propio:
            return _propio_texto(persona, "mis vales", conn)

        import wa_consultas
        return _corto(wa_consultas.vales_de(conn, otro["id"], otro["nombre"]))
    except Exception as exc:
        _log(f"vales_de: {exc}")
        return MENSAJE_ERROR


def presencia_de(nombre_usuario, persona=None, conn=None):
    """
    Ultima deteccion en la red de la oficina, con fuente y hora. La presencia
    es informacion de oficina, no vida privada: no pide permiso.

    Sin registro se dice que no hay dato; si la base falla, tambien (nunca
    "no esta").
    """
    try:
        conn = _conexion(conn)
        quien = _buscar(nombre_usuario, conn)
        if quien is None:
            return MENSAJE_NO_LE_CONOZCO

        import wa_presencia
        datos = wa_presencia.de_usuario(quien["id"], conn=conn)
        if not datos:
            return (f"No tengo registro de que {quien['nombre']} se haya "
                    "conectado a la red de la oficina (no tiene dispositivo "
                    "dado de alta o nunca se le ha visto).")

        estado = ("Ahora mismo esta en la oficina."
                  if datos.get("presente") else
                  "Ahora mismo no aparece en la red de la oficina.")
        return _corto(
            f"{quien['nombre']}: ultima deteccion en la red de la oficina "
            f"{_cuando(datos.get('ultima'))} (fuente: escaneo de red). "
            + estado)
    except Exception as exc:
        _log(f"presencia_de: {exc}")
        return MENSAJE_ERROR


def telefono_de(nombre_usuario, persona=None, conn=None):
    """Telefono publico del personal: lo ve cualquiera que pregunte."""
    try:
        conn = _conexion(conn)
        quien = _buscar(nombre_usuario, conn)
        if quien is None:
            return MENSAJE_NO_LE_CONOZCO
        if not quien["telefono"]:
            return f"No tengo el telefono de {quien['nombre']} registrado."
        return f"{quien['nombre']}: {quien['telefono']}"
    except Exception as exc:
        _log(f"telefono_de: {exc}")
        return MENSAJE_ERROR


# ─── Canalizacion ────────────────────────────────────────────────────────────

def _rutas(conn):
    """
    Mapa tema -> lista de ids/nombres de `wa_bot_rutas`. Si la clave falta o
    viene rota, el reparto por defecto del bot (import perezoso: `wa_bot`
    importa medio bot y no queremos un ciclo al cargar).
    """
    rutas = {}
    try:
        fila = _una(conn, SQL_RUTAS, (CLAVE_RUTAS,))
        texto = str(fila[0] or "").strip() if fila else ""
        if texto:
            datos = json.loads(texto)
            if isinstance(datos, dict):
                rutas = {str(k): v for k, v in datos.items()}
    except Exception as exc:
        _log(f"wa_bot_rutas ilegible: {exc}")
        rutas = {}

    if not rutas:
        try:
            import wa_bot
            rutas = {str(k): list(v) if isinstance(v, (list, tuple)) else [v]
                     for k, v in (getattr(wa_bot, "RUTAS_DEFECTO", {}) or {}).items()}
        except Exception as exc:
            _log(f"sin reparto por defecto: {exc}")
            rutas = {}
    return rutas


def quien_lleva(tema, conn=None):
    """A quien canalizar un tema, con su telefono publico."""
    try:
        clave = _normalizar(tema) or "default"
        conn = _conexion(conn)
        rutas = _rutas(conn)

        valores = rutas.get(clave)
        if valores is None:
            for nombre, valor in rutas.items():
                if _normalizar(nombre) == clave:
                    valores = valor
                    break
        if valores is None:
            valores = rutas.get("default")
        if isinstance(valores, (str, int)):
            valores = [valores]

        directorio = _personal(conn)
        partes, vistos = [], set()
        for valor in valores or []:
            persona = None
            if str(valor).strip().isdigit():
                try:
                    numero = int(valor)
                except (TypeError, ValueError):
                    numero = None
                persona = next((alguien for alguien in directorio
                                if alguien["id"] == numero), None)
            if persona is None:
                persona = _buscar(valor, conn, directorio=directorio)
            if persona is None:
                # Un id o nombre que no esta en el directorio: se cita el
                # nombre y no se inventa el telefono.
                nombre = "" if str(valor).strip().isdigit() else \
                    str(valor).strip()
                if not nombre:
                    continue
                etiqueta, telefono = nombre, ""
            else:
                etiqueta = persona["nombre"]
                telefono = persona["telefono"]

            if not etiqueta or etiqueta.lower() in vistos:
                continue
            vistos.add(etiqueta.lower())
            partes.append(f"{etiqueta} ({telefono})" if telefono else etiqueta)

        if not partes:
            return (f"No tengo registrado quien lleva {clave}; canaliza con "
                    "el equipo de ECCSA.")
        return _corto(f"Quien lleva {clave}: " + ", ".join(partes) + ".")
    except Exception as exc:
        _log(f"quien_lleva: {exc}")
        return MENSAJE_ERROR


# ─── Cotizaciones ────────────────────────────────────────────────────────────

def cotizaciones_recientes(persona, conn=None):
    """Ultimas cotizaciones de materiales, solo para la lista autorizada."""
    try:
        propio = _propio(persona)
        if propio is None:
            return MENSAJE_SIN_PERSONA
        conn = _conexion(conn)
        import wa_politicas
        if not wa_politicas.puede_ver_cotizaciones(propio, conn=conn):
            return MENSAJE_SIN_PERMISO

        import wa_consultas
        return _corto(wa_consultas.responder("cotizaciones", propio,
                                             conn=conn) or MENSAJE_ERROR)
    except Exception as exc:
        _log(f"cotizaciones_recientes: {exc}")
        return MENSAJE_ERROR


def cotizacion_por_folio(folio, persona, conn=None):
    """Una cotizacion por folio, solo para la lista autorizada."""
    try:
        propio = _propio(persona)
        if propio is None:
            return MENSAJE_SIN_PERSONA
        conn = _conexion(conn)
        import wa_politicas
        if not wa_politicas.puede_ver_cotizaciones(propio, conn=conn):
            return MENSAJE_SIN_PERMISO

        numero = str(folio or "").strip().upper()
        encontrado = _FOLIO_RE.match(numero)
        numero = re.sub(r"[^A-Z0-9]", "", encontrado.group(0))[:12] \
            if encontrado else ""
        if not numero:
            return "No me diste un folio de cotizacion."

        import wa_consultas
        return _corto(wa_consultas.responder(f"cotizacion {numero}", propio,
                                             conn=conn) or MENSAJE_ERROR)
    except Exception as exc:
        _log(f"cotizacion_por_folio: {exc}")
        return MENSAJE_ERROR


# ─── Entrada ─────────────────────────────────────────────────────────────────

def ejecutar(nombre, argumentos=None, persona=None, conn=None):
    """
    Corre la herramienta que pidio el modelo. Nombres y parametros cerrados:
    lo que no este en el catalogo se contesta neutro. Nunca lanza.
    """
    nombre = str(nombre or "").strip()
    args = argumentos if isinstance(argumentos, dict) else {}

    def texto(clave):
        return str(args.get(clave) or "").strip()

    try:
        if nombre == "mis_vales":
            return mis_vales(persona, conn=conn)
        if nombre == "mis_reportes":
            return mis_reportes(persona, conn=conn)
        if nombre == "mis_tickets":
            return mis_tickets(persona, conn=conn)
        if nombre == "mis_kilometros":
            return mis_kilometros(persona, conn=conn)
        if nombre == "vales_de":
            return vales_de(texto("nombre_usuario"), persona, conn=conn)
        if nombre == "presencia_de":
            return presencia_de(texto("nombre_usuario"), persona, conn=conn)
        if nombre == "telefono_de":
            return telefono_de(texto("nombre_usuario"), persona, conn=conn)
        if nombre == "quien_lleva":
            return quien_lleva(texto("tema"), conn=conn)
        if nombre == "cotizaciones_recientes":
            return cotizaciones_recientes(persona, conn=conn)
        if nombre == "cotizacion_por_folio":
            return cotizacion_por_folio(texto("folio"), persona, conn=conn)
        return "No tengo esa herramienta."
    except Exception as exc:
        _log(f"ejecutar({nombre}): {exc}")
        return MENSAJE_ERROR
