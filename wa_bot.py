"""
Motor de respuestas del bot publico de WhatsApp de ECCSA
========================================================

`responder()` decide QUE contestar; no manda nada. El que manda es el webhook
(`panel/wa_webhook.py`) con `openwa_client.enviar_texto()`. Separarlo asi es lo
que permite probar el motor sin SQL Server, sin OpenWA y sin WhatsApp.

Contrato:

    responder(chat_id, telefono, texto, kb=None, ahora=None, conn=None) -> str | None
    cargar_kb() -> dict

- `kb` es la base de conocimiento (configuracion + personal). Si no se pasa, se
  lee con `cargar_kb()` (60 s de cache). Los tests pasan un `kb` falso (y con
  `kb` inyectado, sin `conn`, el motor NO abre la base).
- `ahora` permite inyectar la hora de Monterrey en las pruebas.
- `conn` es la conexion a usar para kilometraje y sarcasmo; los tests pasan una
  falsa. Sin `conn` y sin `kb`, se usa la del HUB.
- `None` significa "no contestar": mensaje vacio, solo emojis, grupo, etc.

Reglas de contenido:

- El DATO va siempre primero. El humor, si aplica, va al final y como maximo
  UNA vez por mensaje; nunca dos veces seguidas el mismo chiste.
- Un mensaje que es SOLO un numero (3 a 7 cifras, con o sin comas) de un
  usuario registrado es su lectura de kilometros: se guarda o se actualiza el
  registro de hoy en `HUB_RegistroKilometros`.
- El humor de los registrados sale de sus propios datos (`wa_persona`): vales
  sin comprobante, llegadas tarde, ultimo reporte, odometro. Se apaga con
  `HUB_Config.wa_bot_sarcasmo = 0`.
- Si el mensaje insulta o se burla del bot, primero se acepta la queja en seco
  y luego se remata con UN hecho propio (mismo interruptor). Urgencia,
  factura/cobranza y tres o mas ausencias seguidas lo apagan y se canaliza; a
  un desconocido se le contesta formal, nunca con roast.
- El humor se apaga con palabras urgentes y con los temas factura/cobranza.
- El bot se llama **Volt** y se presenta con su nombre. Ademas, cada
  `wa_volt_cada` interacciones (default 12) puede soltar una linea propia en un
  parrafo aparte (`wa_volt`): solo a registrados, una al dia, nunca con
  urgencias, facturas, cobranza ni tres ausencias seguidas, y sin pasar por la
  IA de redaccion.
- Nunca se dan precios, cotizaciones, datos de otros clientes ni informacion
  interna: se rechaza y se canaliza con el responsable.
- Todo lo que se sabe del personal (nombre y telefono) es publico y se puede
  compartir. La identidad del que escribe se resuelve por los ultimos 10
  digitos del telefono contra `HUB_UsuariosWhatsapp`.
- La presencia es el escaneo del WiFi (`wa_presencia`), no un checador: se
  contesta citando la fuente y la hora, y se avisa una vez de la limitacion.
  Cualquier registrado puede preguntar.
- Los vales de otra persona solo los consulta quien esta en
  `wa_bot_vales_otros` (`wa_politicas`); a los demas se les canaliza.
- La vida privada de otra persona (orientacion, religion, salud, sueldo,
  relaciones, politica, apariencia) no se confirma, no se niega y no se
  bromea: se desvia con humor seco (`wa_privacidad`) y a la tercera se
  canaliza. Aplica igual a administradores y a desconocidos.
- Si el mensaje no se entiende, se dice que tema se alcanzo a entender y, si
  hay responsable en `wa_bot_rutas`, se ofrece. Nunca se inventa el dato.
"""
import json
import random
import re
import time
import unicodedata
from datetime import date, datetime
from urllib.parse import quote

from tz_mx import now_mx
import wa_camaras
import wa_consultas
import wa_menu
import wa_pendientes
import wa_persona
import wa_politicas
import wa_presencia
import wa_privacidad
import wa_redaccion
import wa_volt

SITIO = "https://ecc-sa.com.mx"
MAPA_BASE = "https://maps.google.com/?q="

# Field es donde vive el dato propio del usuario (vales, tickets, reportes y
# kilometraje); el bot manda el enlace de la pantalla que corresponde.
FIELD_URL = "https://field.ecc-sa.com.mx"

# Un enlace con la seccion es la mitad de la respuesta: si el dato no se puede
# leer, se dice y no se inventa nada.
MENSAJE_CONSULTA_ERROR = ("No pude consultar eso en este momento; "
                          "intenta más tarde.")

# Mensajes de mas de esto no se intentan entender: se pide un resumen.
MAX_ENTRADA = 800

# Una respuesta no pasa de aqui: si el humor no cabe, no se agrega.
MAX_RESPUESTA = 800

# Lectura de odometro que se acepta para guardarla.
RANGO_KM = (1000, 2000000)

# Horario de atencion (hora de Monterrey, UTC-6 todo el ano).
# Transición al nuevo horario: a partir del 1 de enero de 2027.
CAMBIO_HORARIO = date(2027, 1, 1)

def _es_horario_nuevo(ahora=None):
    """¿Ya rige el nuevo horario (08:30-18:30 L-V, fines de semana descanso)?"""
    from datetime import date as _date
    momento = ahora if ahora is not None else now_mx()
    if isinstance(momento, datetime) and getattr(momento, "tzinfo", None) is not None:
        from tz_mx import to_mx
        momento = to_mx(momento)
    fecha = momento.date() if hasattr(momento, "date") else momento
    if isinstance(fecha, datetime):
        fecha = fecha.date()
    return fecha >= CAMBIO_HORARIO

def _horario_lv(ahora=None):
    if _es_horario_nuevo(ahora):
        return (8 * 60 + 30, 18 * 60 + 30)   # 08:30 - 18:30
    return (9 * 60, 18 * 60 + 30)            # 09:00 - 18:30

def _horario_sab(ahora=None):
    if _es_horario_nuevo(ahora):
        return None                            # sábado: descanso
    return (9 * 60 + 30, 13 * 60 + 30)       # 09:30 - 13:30

def _horario_texto(ahora=None):
    if _es_horario_nuevo(ahora):
        return "lunes a viernes de 08:30 a 18:30 (sabados y domingos descanso)"
    return "lunes a viernes de 09:00 a 18:30 y sabados de 09:30 a 13:30"

# Compatibilidad: constantes con el valor del día actual.
HORARIO_TEXTO = _horario_texto()
HORARIO_LV = _horario_lv()
HORARIO_SAB = _horario_sab()
# Claves de HUB_Config que forman la base de conocimiento.
CLAVES_CONFIG = {
    "empresa_telefono": "colab_empresa_telefono",
    "empresa_whatsapp": "colab_empresa_whatsapp",
    "direccion": "colab_empresa_direccion",      # opcional: puede no existir
    "horario_texto": "colab_empresa_horario_texto",
    "horario_lv": "colab_empresa_horario_lv",
    "horario_sab": "colab_empresa_horario_sab",
    "rutas": "wa_bot_rutas",                     # JSON tema -> [ids]
    "servicios": "wa_bot_servicios",             # una linea por servicio
    "ia": "wa_bot_ia",                           # "1" = pulir con IA
    "sarcasmo": "wa_bot_sarcasmo",               # "0" = sin sarcasmo
}

KB_TTL = 60
_KB_CACHE = {"kb": None, "ts": 0.0}

KB_DEFECTO = {
    "empresa_telefono": "",
    "empresa_whatsapp": "",
    "direccion": "",
    "horario_texto": HORARIO_TEXTO,
    "horario_lv": "09:00 a 18:30",
    "horario_sab": "09:30 a 13:30",
    "rutas": {},
    "servicios": [],
    "personal": [],
    "ia": "0",
    "sarcasmo": "1",
}

# Reparto por defecto. En la base manda `wa_bot_rutas` (tema -> ids de
# HUB_Users); esto es el respaldo para que el bot nunca se quede mudo si la
# clave todavia no existe o viene vacia.
RUTAS_DEFECTO = {
    "ventas": ["Daniel", "Alejandro"],
    "proyectos": ["Daniel", "Alejandro"],
    "sistemas": ["Héctor"],
    "it": ["Héctor"],
    "facturas": ["Rosy"],
    "cobranza": ["Priscila"],
    "reportes": ["Priscila"],
    "automoviles": ["Priscila"],
    "default": ["Priscila"],
}

# Temas en orden de prioridad: la primera coincidencia gana.
TEMAS = (
    ("facturas", ("factura", "facturas", "facturacion", "cfdi",
                  "comprobante fiscal")),
    ("cobranza", ("cobranza", "cobrar", "pago", "pagos", "adeudo", "adeudos",
                  "saldo", "estado de cuenta")),
    ("reportes", ("reporte de servicio", "reportes de servicio", "reporte",
                  "reportes")),
    ("automoviles", ("automovil", "automoviles", "auto", "autos", "vehiculo",
                     "vehiculos", "flotilla", "unidad", "unidades")),
    ("ventas", ("venta", "ventas", "cotizacion", "cotizaciones", "precio",
                "precios", "cuanto cuesta", "cuanto sale", "costo", "comprar",
                "proyecto", "proyectos")),
    ("sistemas", ("sistema", "sistemas", "soporte", "informatica",
                  "computadora", "computadoras", "red", "redes", "it", "ti")),
)

# Temas que se reconocen cuando el mensaje no alcanzo a ser una consulta ni
# una intencion clara. Solo sirven para decir "entiendo que preguntas por X"
# y canalizar; jamas para contestar un dato que no esta confirmado.
FALLBACK_TEMAS = (
    ("cotización", ("cotizacion", "cotizaciones", "cotizar", "presupuesto"),
     "ventas"),
    ("vales", ("vale", "vales", "comprobante"), "default"),
    ("reportes", ("reporte", "reportes"), "reportes"),
    ("facturas", ("factura", "facturas", "cfdi"), "facturas"),
    ("pagos", ("pago", "pagos", "cobranza", "adeudo", "adeudos"), "cobranza"),
    ("clientes", ("cliente", "clientes"), "default"),
    ("automóviles", ("auto", "autos", "automovil", "automoviles", "vehiculo",
                     "vehiculos", "flotilla"), "automoviles"),
    ("kilómetros", ("kilometro", "kilometros", "km", "odometro"), "automoviles"),
    ("asistencia", ("asistencia", "checador", "entrada", "salida"), "default"),
    ("horarios", ("horario", "horarios"), "default"),
    ("dirección", ("direccion", "ubicacion"), "default"),
    ("teléfonos", ("telefono", "telefonos"), "default"),
    ("sistemas", ("sistema", "sistemas", "soporte", "computadora"), "sistemas"),
    ("proveedores", ("proveedor", "proveedores"), "ventas"),
    ("vacaciones", ("vacacion", "vacaciones", "permiso", "incapacidad"),
     "default"),
)

# Palabras que apagan el humor: si hay una, el mensaje es serio.
URGENTES = ("urgente", "emergencia", "accidente", "riesgo", "fuego",
            "no funciona", "caido", "parado", "hoy mismo")

# Lo que el bot NO comparte nunca (precios, cotizaciones, datos ajenos).
PROHIBIDO = ("precio", "precios", "cuanto cuesta", "cuanto sale", "costo",
             "costos", "cotizacion", "cotizaciones", "cotizar", "descuento",
             "presupuesto", "datos de cliente", "datos del cliente",
             "datos de un cliente",
             "otro cliente", "otros clientes", "informacion interna",
             "informacion confidencial", "nomina", "sueldo", "salario")

INTENCIONES = {
    "horario": ("horario", "horarios", "abierto", "abiertos", "abren", "abre",
                "cierran", "cierra", "cerrado", "cerrados", "atienden",
                "hora de atencion", "a que hora"),
    "direccion": ("direccion", "ubicacion", "donde estan", "donde queda",
                  "donde se encuentran", "como llego", "como llegar", "mapa",
                  "sucursal", "oficina"),
    "telefonos": ("telefono", "telefonos", "numero", "numeros", "contacto",
                  "comunicarme", "llamarlos", "llamar"),
    "servicios": ("servicio", "servicios", "que hacen", "que ofrecen",
                  "a que se dedican", "catalogo"),
    "canalizar": ("hablar con alguien", "hablar con una persona", "con quien",
                  "me pasas", "pasame", "asesor", "ejecutivo", "atiende",
                  "a quien le hablo", "con quien hablo",
                  "con quien me comunico", "quien me puede ayudar",
                  "a quien acudo"),
    "presencia": ("quien esta", "quienes estan", "quien anda", "quienes andan",
                  "quien se encuentra", "quienes se encuentran",
                  "quien esta en la oficina", "quienes estan en la oficina",
                  "hay alguien", "saben quien esta"),
    # Datos propios: una frase confirmada por el usuario, nunca una suposicion.
    # Van despues de las acciones en curso (vale, ticket, foto): «solicitar
    # vale…» no cae aqui porque no trae «mi vale» ni «mi perfil».
    "perfil": ("quien soy", "mi perfil", "mi puesto", "cual es mi puesto",
               "que puesto tengo", "mi puesto en la empresa"),
    "mi_vale": ("mi ultimo vale", "mi ultima solicitud de vale",
                "estado de mi vale", "estado de mis vales", "estado del vale",
                "como va mi vale", "como va el vale", "donde esta mi vale",
                "cuando me dan mi vale", "cuando me dan el vale",
                "cuando me das mi vale", "mi vale ya esta", "ya esta mi vale",
                "ya me dieron mi vale", "mi vale ya salio",
                "mi vale esta listo"),
    "mi_ticket": ("mi ultimo ticket", "estado de mi ticket", "mi ticket",
                  "como va mi ticket", "donde esta mi ticket"),
    # Sinonimos que `wa_consultas` no detecta («kilometraje», «odometro»): el
    # texto lo sigue escribiendo `wa_consultas`, aqui solo se dispara.
    "kilometros": ("kilometraje", "odometro", "cuanto llevo de km",
                  "cuanto llevo de kilometraje", "cuanto llevo recorrido",
                  "km recorridos", "kilometros recorridos"),
    "saludo": ("hola", "buen dia", "buenos dias", "buenas tardes",
               "buenas noches", "buenas", "que tal", "quien eres",
               "quien habla", "informes", "ayuda"),
}

# Frases de RESUMEN de pendientes. Piden el bloque completo, no un tema suelto:
# «mis vales pendientes» NO cae aqui, lo contesta `wa_consultas` primero.
RESUMEN_PENDIENTES = ("que me falta", "que tengo pendiente", "pendientes de hoy",
                      "resumen de hoy", "que debo", "mis pendientes")

# Presencia por red: se cita SIEMPRE la fuente y la hora, y se aclara una vez
# la limitacion (es el WiFi, no un checador).
FUENTE_PRESENCIA = "Según el módulo de asistencia por red"
LIMITE_PRESENCIA = ("La detección es por el WiFi de la oficina; si el teléfono "
                    "está apagado o sin red, puede no aparecer.")

# Tercera persona: no se comparten los vales ajenos sin permiso.
MENSAJE_VALES_AJENOS = ("No puedo compartir los vales de otra persona. Si es "
                        "por trabajo, te canalizo con {responsables}.")

MENU = (
    "Puedo ayudarte con:\n"
    "\n"
    "🕐 1. Horario\n"
    "📍 2. Dirección y mapa\n"
    "📞 3. Teléfonos del equipo\n"
    "🛠️ 4. Servicios\n"
    "💬 5. Hablar con alguien\n"
    "\n"
    "Responde con el número de la opción."
)

# Menu de una linea: cuando ya se dijo algo con gracia, no se repite la lista
# completa; solo se recuerda lo que el bot sabe hacer.
MENU_CORTO = ("Puedo ayudarte con horario, dirección y mapa, teléfonos del "
              "equipo, servicios o pasarle el mensaje a la persona correcta.")

# Menú completo para personal registrado: todo lo que puede hacer con su cuenta.
MENU_INTERNO = (
    "Esto puedo hacer con tu cuenta:\n"
    "\n"
    "📋 Vales y Tickets\n"
    "  1. Pedir vale\n"
    "  2. Mis tickets\n"
    "\n"
    "📄 Reportes\n"
    "  3. Mis reportes\n"
    "  4. Remisiones\n"
    "\n"
    "🚗 Kilómetros y Asistencia\n"
    "  5. Mis kilómetros\n"
    "  6. Qué me falta hoy\n"
    "\n"
    "📁 Archivos\n"
    "  7. Archivos y correos\n"
    "\n"
    "🏢 Oficina\n"
    "  8. Oficina y empresa\n"
    "  9. Galería de fotos\n"
    "\n"
    "Responde con el número."
)

# Números que ejecutan una consulta o acción directa al elegirlos.
MENU_ACCIONES = {
    1: "solicitar vale",
    2: "mis tickets",
    3: "mis reportes",
    4: "mis kilómetros del mes",
    6: "qué me falta hoy",
    8: "quién está en la oficina",
    9: None,  # galería: manejo especial
}

# Detalle de cada opción del menú interno.
MENU_DETALLE = {
    1: ("Vales:\n"
        "- «solicitar vale para Hussmann proyecto HiPot»\n"
        "- «mis vales pendientes»\n"
        "- «mi último vale» o «estado de mi vale»\n"
        "https://field.ecc-sa.com.mx/vales"),
    2: ("Tickets de OxxoGas:\n"
        "- Manda la foto del ticket para registrarlo.\n"
        "- «mis tickets» o «mi último ticket»\n"
        "https://field.ecc-sa.com.mx/tickets"),
    3: ("Reportes de servicio:\n"
        "- «nuevo reporte para Hussmann»\n"
        "- «cerrar reporte RS-00114»\n"
        "- «liga de firma RS-00114»\n"
        "- «pdf del reporte RS-00114»\n"
        "https://field.ecc-sa.com.mx/reportes"),
    4: ("Kilómetros:\n"
        "- Manda el número del odómetro, por ejemplo «179679».\n"
        "- O manda una foto del tablero con la palabra «km».\n"
        "- «mis kilómetros del mes»\n"
        "https://field.ecc-sa.com.mx/kilometros"),
    5: ("Remisiones:\n"
        "- «remisión RM-CM01318-01»\n"
        "- «nueva remisión de la cotización CM01318»\n"
        "https://field.ecc-sa.com.mx/remisiones"),
    6: ("Pendientes:\n"
        "- «qué me falta hoy»\n"
        "Vales, kilómetros, reportes, tickets y cotizaciones."),
    7: ("Archivos y correos:\n"
        "- «busca el manual del PLC»\n"
        "- «busca correos de Fersinsa»\n"
        "- «notifícame el próximo correo de sales@hunsn.com»\n"
        "- «notifícame los correos de sales@hunsn.com por 7 días»\n"
        "- «mis reglas de correo» o «cancela la regla de sales@hunsn.com»"),
    8: ("Oficina y empresa:\n"
        "- «quién está en la oficina»\n"
        "- «horario», «dirección», «teléfonos», «servicios»\n"
        "- «a quién le hablo por facturas»"),
    9: ("Galería de fotos:\n"
        "- Escribe «menu fotos» para abrir el menú de la galería.\n"
        "- Desde ahí elige *subir*: el bot pregunta qué es cada foto.\n"
        "- Para ver álbumes: escribe «albumes».\n"
        "https://photos.ecc-sa.com.mx"),
}

FRASES_MENU = ("menu de", "menu completo", "que puedes hacer",
               "que sabes hacer", "tus funciones", "tus comandos")

# Kilometraje.
MENSAJE_KM_SIN_BASE = ("No pude consultar tu vehículo en este momento; "
                       "intenta más tarde.")
MENSAJE_KM_ERROR = ("No pude guardar la lectura en este momento; "
                    "intenta más tarde.")

# Chistes cortos de oficina. Se usa UNO por mensaje, nunca dos seguidos iguales.
CHISTES = (
    "Por cierto: el cafe de la oficina es el verdadero motor de ECCSA.",
    "Dato curioso: contestar rapido por WhatsApp tambien cuenta como servicio express.",
    "Y si, soy un bot, pero prometo no pedir aumento.",
    "Aqui andamos: ni el lunes se nos escapa.",
    "Modo asistente activado; el cafe lo pongo yo, pero virtual.",
    "Tranquilo, contestar mensajes es lo mio: ni parpadeo.",
)

_ultimo_chiste = None


# ─── Texto ───────────────────────────────────────────────────────────────────

def _normalizar(texto):
    """Minusculas, sin acentos y con espacios colapsados (para comparar)."""
    txt = unicodedata.normalize("NFD", str(texto or ""))
    txt = "".join(c for c in txt if unicodedata.category(c) != "Mn")
    return " ".join(txt.lower().split())


def _con_contenido(norm):
    """True si queda al menos una letra o un digito (descarta emojis y signos)."""
    return any(c.isalnum() for c in norm)


def _contiene(norm, palabras):
    """Coincidencia por palabra completa (evita 'it' dentro de 'solicito')."""
    for palabra in palabras:
        if re.search(r"\b" + re.escape(palabra) + r"\b", norm):
            return True
    return False


def _ultimos10(telefono):
    digitos = re.sub(r"\D", "", str(telefono or ""))
    return digitos[-10:] if len(digitos) >= 10 else ""


def _nombre_pila(nombre):
    partes = str(nombre or "").strip().split()
    if not partes:
        return ""
    primero = partes[0]
    return primero.capitalize() if primero.isupper() else primero


def _telefono_empresa(kb):
    return str(kb.get("empresa_telefono") or "").strip()


def _dato_empresa(kb):
    """Linea con los telefonos publicos de la empresa (o cadena vacia)."""
    tel = _telefono_empresa(kb)
    wa = str(kb.get("empresa_whatsapp") or "").strip()
    if tel and wa and wa != tel:
        return f"Teléfono: {tel} · WhatsApp: {wa}."
    if tel:
        return f"Teléfono: {tel}."
    if wa:
        return f"WhatsApp: {wa}."
    return ""


def _mapa(direccion):
    return MAPA_BASE + quote(direccion, safe="")


# ─── Base de conocimiento ────────────────────────────────────────────────────

def _leer_config(conn):
    """Lee las claves del bot de HUB_Config (sin romper si falta alguna)."""
    claves = list(CLAVES_CONFIG.values())
    marcadores = ", ".join(["%s"] * len(claves))
    cur = conn.cursor()
    try:
        cur.execute(
            f"SELECT Clave, Valor FROM HUB_Config WHERE Clave IN ({marcadores})",
            tuple(claves))
        filas = cur.fetchall() or []
    finally:
        try:
            cur.close()
        except Exception:
            pass

    valores = {}
    for fila in filas:
        try:
            valores[str(fila[0])] = str(fila[1] or "").strip()
        except Exception:
            continue

    kb = {}
    for nombre, clave in CLAVES_CONFIG.items():
        kb[nombre] = valores.get(clave, "")

    # rutas y servicios tienen forma propia.
    rutas = {}
    if kb.get("rutas"):
        try:
            datos = json.loads(kb["rutas"])
            if isinstance(datos, dict):
                rutas = {str(k): v for k, v in datos.items()}
        except Exception:
            rutas = {}
    kb["rutas"] = rutas

    servicios = []
    if kb.get("servicios"):
        servicios = [linea.strip() for linea in str(kb["servicios"]).splitlines()
                     if linea.strip()]
    kb["servicios"] = servicios
    return kb


def _leer_personal(conn):
    """
    Nombre y telefono de todo el personal con WhatsApp registrado. Es publico:
    la empresa decidio que se pueda compartir.
    """
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT u.Id, u.Nombre, w.Telefono "
            "FROM HUB_UsuariosWhatsapp w "
            "JOIN HUB_Users u ON u.Id = w.IdUsuario "
            "WHERE w.Activo = 1")
        filas = cur.fetchall() or []
    finally:
        try:
            cur.close()
        except Exception:
            pass

    personal = []
    for fila in filas:
        try:
            personal.append({
                "id": int(fila[0]),
                "nombre": str(fila[1] or "").strip(),
                "telefono": str(fila[2] or "").strip(),
            })
        except Exception:
            continue
    return personal


def cargar_kb():
    """
    Base de conocimiento del bot: HUB_Config + personal con WhatsApp.

    Cachea 60 s. Si la base falla, devuelve los valores por defecto: el bot
    puede seguir dando horario, menu y canalizacion por nombre en vez de
    quedarse mudo.
    """
    ahora = time.monotonic()
    cache = _KB_CACHE.get("kb")
    if cache is not None and ahora - _KB_CACHE.get("ts", 0.0) < KB_TTL:
        return cache

    kb = {clave: (list(valor) if isinstance(valor, list) else
                  dict(valor) if isinstance(valor, dict) else valor)
          for clave, valor in KB_DEFECTO.items()}
    try:
        import eccsa_db
        # Conexion cacheada por hilo: NO se cierra aqui.
        conn = eccsa_db.get_connection()
        kb.update(_leer_config(conn))
        kb["personal"] = _leer_personal(conn)
    except Exception as exc:
        print(f"[wa_bot] no se pudo cargar la configuracion: {exc}")

    _KB_CACHE["kb"] = kb
    _KB_CACHE["ts"] = ahora
    return kb


def _kb_cache_reset():
    """Solo para pruebas: obliga a releer la configuracion."""
    _KB_CACHE["kb"] = None
    _KB_CACHE["ts"] = 0.0


# ─── Personal y canalizacion ─────────────────────────────────────────────────

def _identificar(telefono, kb):
    """
    Quien escribe, por los ultimos 10 digitos. Si no esta registrado o la
    consulta fallo (kb sin personal), se trata como desconocido.
    """
    digitos = _ultimos10(telefono)
    if not digitos:
        return None
    for persona in kb.get("personal") or []:
        if not isinstance(persona, dict):
            continue
        if _ultimos10(persona.get("telefono")) == digitos:
            return persona
    return None


def identificar(telefono, kb=None):
    """
    Persona registrada que escribe desde `telefono`, o None.

    Es la puerta pública de `_identificar`: la usan las acciones que escriben
    en Field (`wa_acciones`) para resolver el `IdUsuario` por el teléfono,
    igual que el resto del bot. Sin `kb` se lee la configuración (60 s de
    cache); cualquier fallo devuelve None, que es el caso "desconocido".
    """
    try:
        if kb is None:
            kb = cargar_kb()
        return _identificar(telefono, kb)
    except Exception as exc:
        print(f"[wa_bot] no se pudo identificar el telefono: {exc}")
        return None


def _buscar_personal(valor, kb):
    """Resuelve un id o un nombre de `wa_bot_rutas` contra el personal."""
    personal = [p for p in (kb.get("personal") or []) if isinstance(p, dict)]
    txt = str(valor).strip()
    for persona in personal:
        if persona.get("id") is not None and str(persona["id"]) == txt:
            return persona
    norm = _normalizar(txt)
    if norm:
        for persona in personal:
            nombre = _normalizar(persona.get("nombre"))
            if nombre and (nombre == norm or nombre.startswith(norm + " ")):
                return persona
    return None


def _resolver_ruta(tema, kb):
    """
    Lista de `(nombre, telefono)` para un tema. Manda `wa_bot_rutas`; si la
    clave no existe o no cubre el tema, se usa RUTAS_DEFECTO.
    """
    tema = _normalizar(tema) or "default"
    rutas = kb.get("rutas") if isinstance(kb.get("rutas"), dict) else {}

    valores = rutas.get(tema)
    if valores is None:
        for clave, valor in rutas.items():
            if _normalizar(clave) == tema:
                valores = valor
                break
    # El mapa configurado manda; si no cubre el tema, va el reparto por
    # defecto del tema (sistemas -> Hector, etc.) y al final el default.
    if valores is None:
        valores = RUTAS_DEFECTO.get(tema)
    if valores is None:
        valores = rutas.get("default")
    if valores is None:
        valores = RUTAS_DEFECTO["default"]
    if isinstance(valores, (str, int)):
        valores = [valores]

    items, vistos = [], set()
    for valor in valores or []:
        persona = _buscar_personal(valor, kb)
        if persona:
            nombre = str(persona.get("nombre") or "").strip()
            telefono = str(persona.get("telefono") or "").strip()
        elif str(valor).strip().isdigit():
            # Un id que no esta en HUB_UsuariosWhatsapp: no se inventa nombre.
            nombre, telefono = "", ""
        else:
            nombre, telefono = str(valor).strip(), ""
        clave = (nombre.lower(), telefono)
        if nombre and clave not in vistos:
            vistos.add(clave)
            items.append((nombre, telefono))
    return items


def _frase_responsables(items, kb):
    """'Daniel (5281...) y Alejandro (5281...)' + telefono de la empresa."""
    partes, falta_telefono = [], False
    for nombre, telefono in items:
        if telefono:
            partes.append(f"{nombre} ({telefono})")
        else:
            partes.append(nombre)
            falta_telefono = True

    if not partes:
        frase = "el equipo de ECCSA"
        falta_telefono = True
    elif len(partes) == 1:
        frase = partes[0]
    else:
        frase = ", ".join(partes[:-1]) + " y " + partes[-1]

    texto = frase
    if falta_telefono:
        dato = _dato_empresa(kb)
        if dato:
            texto += f". {dato}"
    return texto


def _respuesta_canalizar(kb, tema, prefijo=None):
    items = _resolver_ruta(tema, kb)
    frase = _frase_responsables(items, kb)
    cuerpo = f"te canalizo con {frase}"
    if not cuerpo.endswith("."):
        cuerpo += "."
    if prefijo:
        return f"{prefijo} {cuerpo}"
    return cuerpo[0].upper() + cuerpo[1:]


def _persona_mencionada(norm, kb):
    """Primera persona del equipo cuyo nombre de pila aparece en el mensaje."""
    for persona in kb.get("personal") or []:
        if not isinstance(persona, dict):
            continue
        nombre = str(persona.get("nombre") or "").strip()
        if not nombre:
            continue
        pila = _normalizar(nombre.split()[0])
        if len(pila) >= 3 and re.search(r"\b" + re.escape(pila) + r"\b", norm):
            return persona
    return None


def _tema(norm):
    """Tema de negocio del mensaje (o None si no se reconoce)."""
    for tema, palabras in TEMAS:
        if _contiene(norm, palabras):
            return tema
    return None


def _es_urgente(norm):
    return _contiene(norm, URGENTES)


def _es_resumen_pendientes(norm):
    """True si pide el resumen completo de lo que le falta hoy."""
    return _contiene(norm, RESUMEN_PENDIENTES)


def _es_prohibido(norm):
    return _contiene(norm, PROHIBIDO)


def _tema_fallback(norm):
    """Tema amplio del mensaje no entendido: `(etiqueta, ruta)` o `(None, None)`."""
    for etiqueta, palabras, ruta in FALLBACK_TEMAS:
        if _contiene(norm, palabras):
            return etiqueta, ruta
    return None, None


def _es_presencia_global(norm):
    return _contiene(norm, INTENCIONES["presencia"])


def _es_presencia_personal(norm):
    """«¿está X?», «¿ya llegó X?»: hace falta una persona nombrada aparte."""
    return _contiene(norm, ("esta", "estan", "llego", "llega", "llegaron",
                            "vino", "vinieron", "ha llegado", "han llegado",
                            "anda", "andan", "se encuentra", "aparecio"))


def _hora(valor):
    """Hora corta `HH:MM` de un datetime o de un texto con hora."""
    if isinstance(valor, datetime):
        return valor.strftime("%H:%M")
    texto = str(valor or "").strip()
    m = re.search(r"(\d{1,2}):(\d{2})", texto)
    if m:
        return f"{int(m.group(1)):02d}:{m.group(2)}"
    return texto


def _lista_nombres(nombres):
    """«Ana, Luis y Pedro»."""
    partes = [str(n).strip() for n in nombres if str(n or "").strip()]
    if not partes:
        return ""
    if len(partes) == 1:
        return partes[0]
    return ", ".join(partes[:-1]) + " y " + partes[-1]


def _respuesta_presencia(conn=None, ahora=None, persona=None):
    """
    Quien esta en la oficina, citando fuente y hora. Con `persona`, la ultima
    deteccion de esa persona; sin ella, la lista de presentes.

    La deteccion es del WiFi, no un checador: el texto lo dice y nunca
    convierte un escaneo viejo en un "si esta".
    """
    if persona:
        nombre = _nombre_pila(persona.get("nombre")) or "esa persona"
    else:
        nombre = ""

    try:
        minutos = wa_presencia.minutos_ventana(conn)
        if persona:
            datos = wa_presencia.de_usuario(persona.get("id"), conn=conn,
                                            minutos=minutos, ahora=ahora)
            if datos is None:
                return (f"{FUENTE_PRESENCIA}, no tengo registro de {nombre}. "
                        f"{LIMITE_PRESENCIA}")
            hora = _hora(datos.get("ultima"))
            if datos.get("presente"):
                texto = (f"{FUENTE_PRESENCIA}, {nombre} está en la oficina: "
                         f"se le detectó a las {hora}.")
            else:
                texto = (f"{FUENTE_PRESENCIA}, a {nombre} se le detectó por "
                         f"última vez a las {hora}; después de eso no ha "
                         "aparecido.")
            return f"{texto} {LIMITE_PRESENCIA}"

        lista = wa_presencia.presentes(conn=conn, minutos=minutos, ahora=ahora)
    except Exception as exc:
        print(f"[wa_bot] sin presencia por red: {exc}")
        return ("No pude consultar el módulo de asistencia por red en este "
                "momento; intenta más tarde.")

    if not lista:
        momento = ahora or now_mx()
        return (f"{FUENTE_PRESENCIA}, a las {_hora(momento)} no hay nadie "
                f"detectado. {LIMITE_PRESENCIA}")

    horas = [_hora(p.get("ultima")) for p in lista if p.get("ultima")]
    hora = max(horas) if horas else _hora(ahora or now_mx())
    gente = "persona" if len(lista) == 1 else "personas"
    nombres = _lista_nombres([p.get("nombre") for p in lista])
    return (f"{FUENTE_PRESENCIA}, a las {hora} hay {len(lista)} {gente}: "
            f"{nombres}. {LIMITE_PRESENCIA}")


def _persona_ajena_vales(norm, persona, kb):
    """
    La persona de la que se preguntan los vales, si NO es quien escribe. Con
    «mis vales» o sin una tercera persona clara devuelve None.
    """
    if wa_consultas.tema(norm) != "vales":
        return None
    if _contiene(norm, ("mis", "mios", "mias", "tengo")):
        return None
    otro = _persona_mencionada(norm, kb)
    if not otro or otro.get("id") == persona.get("id"):
        return None
    if not _contiene(norm, ("tiene", "tienen", "debe", "deben", "de", "del",
                            "cuantos", "cuantas", "cuales")):
        return None
    return otro


def _respuesta_vales_ajenos(persona, otro, kb, conn=None):
    """
    Vales de otra persona: solo con permiso de `wa_bot_vales_otros`. Sin
    permiso se canaliza; con permiso se lista igual que la consulta propia,
    pero en tercera persona.
    """
    if not wa_politicas.puede_ver_vales_de(persona.get("id"), conn=conn):
        items = _resolver_ruta("cobranza", kb)
        return MENSAJE_VALES_AJENOS.format(
            responsables=_frase_responsables(items, kb))
    try:
        if conn is None:
            conn = _conexion()
        nombre = str(otro.get("nombre") or "").strip()
        return wa_consultas.vales_de(conn, otro.get("id"), nombre)
    except Exception as exc:
        print(f"[wa_bot] sin vales de {otro.get('id')}: {exc}")
        return wa_consultas.MENSAJE_ERROR


# ─── Datos publicos ──────────────────────────────────────────────────────────

def _esta_abierto(ahora=None):
    """L-V 08:30-18:30 (a partir de 2027), antes 09:00-18:30, sabado descanso, domingo cerrado."""
    momento = ahora or now_mx()
    if isinstance(momento, datetime) and momento.tzinfo is not None:
        from tz_mx import to_mx
        momento = to_mx(momento)
    minuto = momento.hour * 60 + momento.minute
    if momento.weekday() <= 4:            # lunes a viernes
        lv = _horario_lv(momento)
        return lv[0] <= minuto <= lv[1]
    if momento.weekday() == 5:            # sabado
        sab = _horario_sab(momento)
        if sab is None:
            return False                  # sabado: descanso (a partir de 2027)
        return sab[0] <= minuto <= sab[1]
    return False                          # domingo


def _respuesta_horario(kb, ahora=None):
    estado = "abiertos" if _esta_abierto(ahora) else "cerrados"
    horario = str(kb.get("_horario_texto(ahora)") or _horario_texto(ahora)).strip().rstrip(".")
    return f"Ahora estamos {estado}. Horario: {horario}."


def _respuesta_direccion(kb):
    direccion = str(kb.get("direccion") or "").strip()
    if direccion:
        return (f"Estamos en {direccion}. Mapa: {_mapa(direccion)} "
                f"Sitio: {SITIO}.")
    texto = "No tengo cargada la dirección exacta."
    dato = _dato_empresa(kb)
    if dato:
        texto += f" Te la comparte el equipo: {dato}"
    return f"{texto} Sitio: {SITIO}."


def _respuesta_telefonos(kb, persona=None):
    if persona:
        nombre = str(persona.get("nombre") or "").strip()
        telefono = str(persona.get("telefono") or "").strip()
        texto = f"{nombre}: {telefono}." if telefono else f"{nombre} no tiene teléfono registrado."
        dato = _dato_empresa(kb)
        return f"{texto} {dato}".strip()

    lineas = [f"- {p.get('nombre')}: {p.get('telefono')}"
              for p in (kb.get("personal") or [])
              if isinstance(p, dict) and p.get("nombre") and p.get("telefono")]
    if lineas:
        texto = "Teléfonos del equipo:\n" + "\n".join(lineas)
        dato = _dato_empresa(kb)
        return f"{texto}\n{dato}".strip()
    dato = _dato_empresa(kb)
    return dato or f"Te comparten el teléfono en {SITIO}."


def _respuesta_servicios(kb):
    servicios = [s for s in (kb.get("servicios") or []) if str(s).strip()]
    if servicios:
        return "Servicios:\n" + "\n".join(f"- {s}" for s in servicios)
    dato = _dato_empresa(kb)
    return ("No tengo el catálogo a mano." +
            (f" Te lo comparten: {dato}" if dato else f" Escríbenos en {SITIO}."))


# ─── Kilometraje ─────────────────────────────────────────────────────────────

SQL_AUTO_ASIGNADO = """
    SELECT TOP 1 Id, MarcaModelo, Placas
    FROM HUB_Automoviles
    WHERE IdUsuarioAsignado = %s
    ORDER BY Id
"""

SQL_AUTO_POR_TEXTO = """
    SELECT TOP 2 Id, MarcaModelo, Placas, IdUsuarioAsignado
    FROM HUB_Automoviles
    WHERE MarcaModelo LIKE %s OR Placas LIKE %s
    ORDER BY Id
"""

SQL_KM_HOY = """
    SELECT TOP 1 Id
    FROM HUB_RegistroKilometros
    WHERE IdUsuario = %s AND IdAutomovil = %s
      AND CAST(FechaHora AS DATE) = CAST(GETDATE() AS DATE)
    ORDER BY Id DESC
"""

SQL_KM_ACTUALIZAR = """
    UPDATE HUB_RegistroKilometros
    SET Kilometros = %s, FechaHora = GETDATE()
    WHERE Id = %s
"""

SQL_KM_INSERTAR = """
    INSERT INTO HUB_RegistroKilometros (IdAutomovil, Kilometros, IdUsuario,
                                        FechaHora)
    VALUES (%s, %s, %s, GETDATE())
"""


def _conexion():
    """Conexion del HUB; los tests la sustituyen."""
    import eccsa_db
    return eccsa_db.get_connection()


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


def _ejecutar(conn, sql, params):
    cur = conn.cursor()
    try:
        cur.execute(sql, params)
    finally:
        try:
            cur.close()
        except Exception:
            pass


def _auto_asignado(conn, usuario_id):
    """
    El auto del usuario (`IdUsuarioAsignado`). Si tiene varios, el de Id menor:
    el bot no elige por gusto, sigue el orden de la base.
    """
    fila = _una(conn, SQL_AUTO_ASIGNADO, (usuario_id,))
    if not fila:
        return None
    try:
        return {"id": int(fila[0]),
                "marca": str(fila[1] or "").strip(),
                "placas": str(fila[2] or "").strip()}
    except (TypeError, ValueError, IndexError):
        return None


def auto_asignado(conn, usuario_id):
    """
    Vehículo asignado al usuario (`HUB_Automoviles.IdUsuarioAsignado`), o None.

    Puerta pública de `_auto_asignado` para las acciones que escriben en Field
    (`wa_acciones`): el ticket se registra contra el mismo auto que usa el
    kilometraje, sin una segunda consulta que pueda decir otra cosa.
    """
    return _auto_asignado(conn, usuario_id)


def _auto_por_texto(conn, usuario_id, texto):
    """
    Auto que coincide con placa o marca/modelo.

    Se permite si está libre (los autos compartidos no tienen asignación) o si
    está asignado a quien escribe. Un auto asignado a otra persona no se toca.
    """
    texto = " ".join(str(texto or "").split())
    if not texto:
        return None
    patron = f"%{texto}%"
    try:
        cur = conn.cursor(as_dict=True)
        try:
            cur.execute(SQL_AUTO_POR_TEXTO, (patron, patron))
            filas = cur.fetchall() or []
        finally:
            try:
                cur.close()
            except Exception:
                pass
    except Exception as exc:
        print(f"[wa_bot] sin búsqueda de vehículo: {exc}")
        return None
    libres = []
    for fila in filas:
        asignado = fila.get("IdUsuarioAsignado")
        if asignado not in (None, 0) and int(asignado) != int(usuario_id):
            continue
        libres.append(fila)
    if len(libres) != 1:
        return None
    fila = libres[0]
    try:
        return {"id": int(fila["Id"]), "marca": str(fila.get("MarcaModelo") or "").strip(),
                "placas": str(fila.get("Placas") or "").strip()}
    except (TypeError, ValueError, KeyError):
        return None


def _guardar_lectura(conn, usuario_id, auto_id, kilometros):
    """
    Un registro por usuario y auto por dia: si ya hay uno de hoy se actualiza
    (la ultima lectura del dia manda), si no se crea. Devuelve el estado.
    """
    fila = _una(conn, SQL_KM_HOY, (usuario_id, auto_id))
    if fila:
        _ejecutar(conn, SQL_KM_ACTUALIZAR, (int(kilometros), int(fila[0])))
        estado = "actualizado"
    else:
        _ejecutar(conn, SQL_KM_INSERTAR,
                  (int(auto_id), int(kilometros), int(usuario_id)))
        estado = "nuevo"
    conn.commit()
    return estado


def _sarcasmo_final(usuario_id, conn, kb):
    """Una linea de sarcasmo propio, o "" (interruptor, hechos o error)."""
    if not _sarcasmo_activo(kb):
        return ""
    try:
        # La cache se tira: el hecho que se acaba de escribir tiene que salir.
        wa_persona.olvidar(usuario_id)
        if not wa_persona.roast_disponible(usuario_id, conn=conn):
            return ""
        datos = wa_persona.hechos(usuario_id, conn=conn)
        frase = wa_persona.sarcasmo(usuario_id, hechos=datos, conn=conn)
        if not frase:
            return ""
        wa_persona.marcar_roast(usuario_id, conn=conn)
        razon = wa_persona.motivo(datos)
        return f"{frase}\n\nPor qué: {razon}." if razon else frase
    except Exception as exc:
        print(f"[wa_bot] sin sarcasmo de {usuario_id}: {exc}")
        return ""


def _respuesta_lectura(lectura, persona, kb, conn=None, vehiculo_texto=None):
    """
    Contesta una lectura de kilometros: confirmacion con el auto, o el aviso de
    que no tiene vehiculo / la lectura esta fuera de rango. Nunca inventa.

    `vehiculo_texto` es opcional: «odómetro Versa Acero 153738 km». Si viene,
    se busca entre los autos ASIGNADOS al usuario; un auto ajeno no se toca.
    """
    nombre = _nombre_pila(persona.get("nombre"))
    quien = f", {nombre}" if nombre else ""
    propio = persona.get("id")

    try:
        if conn is None:
            conn = _conexion()
        auto = (_auto_por_texto(conn, propio, vehiculo_texto)
                if vehiculo_texto else _auto_asignado(conn, propio))
    except Exception as exc:
        print(f"[wa_bot] sin vehiculo de {propio}: {exc}")
        return MENSAJE_KM_SIN_BASE

    if auto is None and vehiculo_texto:
        return (f"No encontré un vehículo «{vehiculo_texto}» asignado a ti. "
                "Revisa el nombre o la placa; no guardé la lectura.")

    if auto is None:
        if _sarcasmo_activo(kb):
            cuerpo = (f"¿{lectura:,.0f} qué{quien}? ¿Kilómetros, pesos o "
                      "excusas? No tienes vehículo asignado.")
        else:
            cuerpo = (f"No tienes vehículo asignado{quien}, así que no "
                      f"registré los {lectura:,.0f}.")
        return f"{cuerpo}\n\n{MENU_CORTO}"

    if not (RANGO_KM[0] <= lectura <= RANGO_KM[1]):
        return (f"{lectura:,.0f} no parece una lectura de odómetro: el rango "
                f"va de {RANGO_KM[0]:,} a {RANGO_KM[1]:,} km. "
                "¿Te equivocaste al escribirlo? No guardé nada.")

    try:
        estado = _guardar_lectura(conn, propio, auto["id"], lectura)
    except Exception as exc:
        print(f"[wa_bot] no se pudo guardar la lectura de {propio}: {exc}")
        return MENSAJE_KM_ERROR

    auto_texto = auto["marca"] or "tu auto"
    if auto["placas"]:
        auto_texto += f" ({auto['placas']})"
    verbo = "Actualicé" if estado == "actualizado" else "Registré"
    texto = f"{verbo} {lectura:,.0f} km en {auto_texto}{quien}."

    frase = _sarcasmo_final(propio, conn, kb)
    if _cabe(texto, frase):
        return f"{texto}\n\n{frase}"
    return texto


# ─── Datos propios en una frase (sin IA) ─────────────────────────────────────
#
# «Mi último vale», «mi último ticket», «mi perfil» y «estado del reporte
# RS-00114» se contestan con una consulta directa, no con una llamada a la IA.
# Son frases completas y confirmadas por el dueño: ninguna es una respuesta
# posible de una accion en curso (por eso `pide_otra_consulta` las reconoce y
# cancela la accion, igual que hace con la busqueda de archivos).
#
# Todo esto es del usuario que escribe: el filtro por `IdSolicitante` /
# `IdUsuario` va en el SQL, no en el texto, y es lo que impide que alguien vea
# el reporte ajeno pidiendo el folio.

MESES = ("ene", "feb", "mar", "abr", "may", "jun",
         "jul", "ago", "sep", "oct", "nov", "dic")

SQL_VALE_ULTIMO = """
    SELECT TOP 1 v.Id, v.FechaSolicitud, v.MontoUnit, v.Estatus,
                 v.FechaAprobado
    FROM HUB_SolicitudVales v
    WHERE v.IdSolicitante = %s
    ORDER BY v.FechaSolicitud DESC, v.Id DESC
"""

SQL_TICKET_ULTIMO = """
    SELECT TOP 1 FolioTicket, Descripcion, FechaRegistro, Estacion
    FROM HUB_OxxoGasTickets
    WHERE IdUsuario = %s
    ORDER BY FechaRegistro DESC, Id DESC
"""

SQL_REPORTE_FOLIO = """
    SELECT TOP 1 r.IdReporte, r.Folio, r.Fecha, r.Cliente, r.Estatus
    FROM ReportesServicio r
    JOIN ReportesServicioTecnicos t ON t.IdReporte = r.IdReporte
    WHERE t.IdUsuario = %s AND r.Folio = %s AND ISNULL(r.Eliminado, 0) = 0
    ORDER BY r.Fecha DESC, r.IdReporte DESC
"""

# `Puesto` es de la migracion 0045 de Admon. Si esa columna no esta, se
# pregunta solo el nombre: el perfil se contesta igual y no se inventa el
# puesto.
SQL_PERFIL = """
    SELECT TOP 1 u.Nombre, u.Puesto
    FROM HUB_Users u
    WHERE u.Id = %s
"""

SQL_PERFIL_SIN_PUESTO = """
    SELECT TOP 1 u.Nombre
    FROM HUB_Users u
    WHERE u.Id = %s
"""


def _fecha_dato(valor):
    """Fecha corta del dato («26 nov 2026»), o el texto si no parsea."""
    if isinstance(valor, datetime):
        momento = valor
    elif isinstance(valor, date):
        momento = datetime(valor.year, valor.month, valor.day)
    else:
        texto = str(valor or "").strip()
        momento = None
        for formato in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d/%m/%Y"):
            try:
                momento = datetime.strptime(texto[:19], formato)
                break
            except ValueError:
                continue
        if momento is None:
            return texto or "sin fecha"
    return f"{momento.day} {MESES[momento.month - 1]} {momento.year}"


def _dinero(valor):
    try:
        return f"${float(valor or 0):,.2f}"
    except (TypeError, ValueError):
        return "$0.00"


def _folio_reporte(norm):
    """
    Folio `RS-00114` del mensaje, o "" si no pide un reporte por folio.

    Se arma con los digitos que escribio la persona (rellenados a 5, que es el
    formato de `ReportesServicio.Folio`); el filtro de dueño lo pone el SQL.
    """
    if not _contiene(norm, ("reporte", "reportes")):
        return ""
    m = re.search(r"\brs[\s\-]*(\d{1,6})\b", norm)
    if not m:
        return ""
    return "RS-" + m.group(1).zfill(5)


def _pregunta_cuando(norm):
    """True si pregunta por una fecha («cuándo me dan mi vale»)."""
    return _contiene(norm, ("cuando", "que dia", "que fecha"))


def _es_consulta_datos_propios(norm):
    """True si el mensaje pide un dato propio con una frase especifica."""
    return bool(_folio_reporte(norm)
                or _contiene(norm, INTENCIONES["perfil"])
                or _contiene(norm, INTENCIONES["mi_ticket"])
                or _contiene(norm, INTENCIONES["mi_vale"])
                or _contiene(norm, INTENCIONES["kilometros"]))


def _respuesta_vale_propio(persona, norm, conn):
    """Su ultimo vale, con folio, monto, fecha, estatus y enlace."""
    fila = _una(conn, SQL_VALE_ULTIMO, (persona.get("id"),))
    if not fila:
        return "No tienes vales registrados a tu nombre."
    try:
        folio = f"VL-{int(fila[0]):05d}"
    except (TypeError, ValueError):
        folio = "(sin folio)"
    estatus = str(fila[3] or "").strip() or "sin estatus"
    texto = (f"Tu último vale: {folio} · {_dinero(fila[2])} · "
             f"solicitado el {_fecha_dato(fila[1])} · Estatus: {estatus}.")
    aprobado = fila[4] if len(fila) > 4 else None
    if aprobado:
        texto += f" Aprobado el {_fecha_dato(aprobado)}."
    elif _pregunta_cuando(norm):
        texto += " No tengo registrada una fecha de entrega."
    return texto + f"\nVer en Field: {FIELD_URL}/vales"


def _respuesta_ticket_propio(persona, conn):
    """Su ultimo ticket de OxxoGas, con folio, fecha, estacion y enlace."""
    fila = _una(conn, SQL_TICKET_ULTIMO, (persona.get("id"),))
    if not fila:
        return "No tienes tickets de OxxoGas registrados."
    folio = str(fila[0] or "").strip() or "(sin folio)"
    texto = f"Tu último ticket: {folio} · {_fecha_dato(fila[2])}"
    estacion = str(fila[3] or "").strip()
    if estacion:
        texto += f" · Estación {estacion}"
    texto += "."
    descripcion = str(fila[1] or "").strip()
    if descripcion:
        texto += f" {descripcion}."
    return texto + f"\nVer en Field: {FIELD_URL}/tickets"


def _respuesta_reporte_folio(persona, folio, conn):
    """
    Reporte por folio, solo si es suyo (`ReportesServicioTecnicos`). Si el
    folio es de otra persona, la respuesta es la misma que si no existiera:
    asi no se confirma que existe.
    """
    fila = _una(conn, SQL_REPORTE_FOLIO, (persona.get("id"), folio))
    if not fila:
        return f"No encontré el reporte {folio} a tu nombre."
    texto = (f"Reporte {str(fila[1] or folio).strip()} · "
             f"{_fecha_dato(fila[2])} · "
             f"{str(fila[3] or '').strip() or 'sin cliente'} · "
             f"Estatus: {str(fila[4] or '').strip() or 'sin estatus'}.")
    return texto + f"\nÁbrelo en Field: {FIELD_URL}/reportes/{int(fila[0])}"


def _respuesta_perfil(persona, conn):
    """Su nombre y su puesto (y su WhatsApp, que ya es publico para el bot)."""
    try:
        fila = _una(conn, SQL_PERFIL, (persona.get("id"),))
    except Exception as exc:
        print(f"[wa_bot] perfil sin la columna Puesto: {exc}")
        fila = _una(conn, SQL_PERFIL_SIN_PUESTO, (persona.get("id"),))
        fila = (fila[0], "") if fila else None
    if not fila:
        # La configuracion del bot ya trae el nombre: se usa y no se inventa.
        fila = (persona.get("nombre"), "")
    nombre = str(fila[0] or "").strip() or "sin nombre"
    puesto = str(fila[1] or "").strip()
    texto = f"Eres {nombre}."
    texto += f" Puesto: {puesto}." if puesto else " Puesto: no registrado."
    telefono = str(persona.get("telefono") or "").strip()
    if telefono:
        texto += f" WhatsApp: {telefono}."
    return texto


def _respuesta_kilometraje(conn, usuario_id):
    """
    Kilometraje por los sinonimos que `wa_consultas` no reconoce
    («kilometraje», «odometro»). El texto no se reescribe aqui: se pide la
    consulta canonica, para que haya una sola definicion del recorrido.
    """
    return wa_consultas.responder("kilometros", usuario_id, conn=conn)


def _respuesta_datos_propios(norm, persona, conn, permitido=True):
    """
    Contesta un dato propio pedido con una frase concreta, o None si el
    mensaje no es una de esas frases. Sin `permitido` (kb inyectado y sin
    conexion) no se toca la base: es el contrato del motor.
    """
    if not persona or not permitido:
        return None
    if not _es_consulta_datos_propios(norm):
        return None
    try:
        if conn is None:
            conn = _conexion()
        folio = _folio_reporte(norm)
        if folio:
            return _respuesta_reporte_folio(persona, folio, conn)
        if _contiene(norm, INTENCIONES["perfil"]):
            return _respuesta_perfil(persona, conn)
        if _contiene(norm, INTENCIONES["mi_ticket"]):
            return _respuesta_ticket_propio(persona, conn)
        if _contiene(norm, INTENCIONES["mi_vale"]):
            return _respuesta_vale_propio(persona, norm, conn)
        return _respuesta_kilometraje(conn, persona.get("id"))
    except Exception as exc:
        print(f"[wa_bot] consulta propia: {exc}")
        return MENSAJE_CONSULTA_ERROR


# ─── Humor ───────────────────────────────────────────────────────────────────

def _elegir_chiste():
    """Un chiste al azar, nunca el mismo que el anterior."""
    global _ultimo_chiste
    opciones = [i for i in range(len(CHISTES)) if i != _ultimo_chiste]
    indice = random.choice(opciones) if opciones else 0
    _ultimo_chiste = indice
    return CHISTES[indice]


def _sarcasmo_activo(kb):
    """Interruptor `wa_bot_sarcasmo`: apagado solo con un '0' explicito."""
    if not isinstance(kb, dict):
        return True
    valor = kb.get("sarcasmo")
    if valor is None:
        return True
    return str(valor).strip().lower() not in ("0", "false", "no", "off")


def _sarcasmo_diferido(persona, kb, conn=None, permitido=True):
    """
    Funcion sin argumentos que entrega UNA linea de sarcasmo con un hecho real
    del usuario, o `""`.

    Es diferida a proposito: el sarcasmo cuesta consultas, y en urgencias,
    facturas o partidas ni se pide. `permitido=False` (kb inyectado sin
    conexion, es decir una prueba) mantiene el motor sin tocar la base.
    """
    if not persona or not permitido or not _sarcasmo_activo(kb):
        return None
    estado = {"hecho": False, "frase": ""}

    def obtener():
        if estado["hecho"]:
            return estado["frase"]
        estado["hecho"] = True
        try:
            estado["frase"] = wa_persona.sarcasmo(persona.get("id"), conn=conn)
        except Exception as exc:
            print(f"[wa_bot] sin sarcasmo: {exc}")
            estado["frase"] = ""
        return estado["frase"]

    return obtener


def _con_humor(texto, persona, norm, tema, siempre=False, obtener=None):
    """
    Agrega UNA linea de humor al final si el que escribe esta registrado y el
    mensaje no es urgente ni de factura/cobranza. El dato ya va en `texto`.

    Primero se intenta el sarcasmo con un hecho propio (`obtener`, que puede
    venir desactivado: ver `_sarcasmo_diferido`); si no hay hecho real, cae al
    chiste de oficina. Nunca los dos: el que habla es uno.

    Se calla cuando la respuesta es negativa ("no tienes...", "no encontre...")
    o es una canalizacion: burlarse de un problema o de un dato que no existe
    es justo lo que un cliente interno no agradece. En el saludo si va, y en el
    resto es ocasional para que no se vuelva ruido.
    """
    if not persona or _es_urgente(norm) or tema in ("facturas", "cobranza"):
        return texto
    plano = _normalizar(texto)
    if any(marca in plano for marca in ("no tienes", "no encontre", "no pude",
                                        "no hay", "solo las consulta",
                                        "te canalizo")):
        return texto
    # Un desglose de cotización (costos, partidas) no lleva chiste: tapa datos.
    if plano.startswith("cotizacion") or "partidas:" in plano:
        return texto
    if obtener is not None:
        frase = obtener()
        if _cabe(texto, frase):
            return f"{texto}\n\n{frase}"
    saludo = plano.startswith("hola")
    if not (siempre or saludo) and random.random() > 0.5:
        return texto
    return f"{texto}\n\n{_elegir_chiste()}"


# ─── Saludos ─────────────────────────────────────────────────────────────────

CAPACIDADES = ("horario, dirección y mapa, teléfonos del equipo, servicios, "
               "y canalización con la persona correcta")


def _saludo_desconocido():
    return (f"Soy Volt, el asistente de ECCSA. Con gusto te ayudo con "
            f"{CAPACIDADES}. ¿Qué necesitas?")


def _saludo_registrado(nombre):
    return (f"¡Hola, {nombre}! Soy Volt, el asistente de ECCSA. Puedo ayudarte "
            f"con {CAPACIDADES}, y decirte qué te falta hoy. Cuando esté "
            "disponible, también podrás consultar aquí tus tickets, vales y "
            "reportes.")


# ─── Entrada ─────────────────────────────────────────────────────────────────

def _opcion_menu(norm):
    """Numero de opcion del menu escrito por el contacto (1-5), o None."""
    m = re.match(r"^(?:opcion\s*)?([1-5])$", norm.strip())
    return int(m.group(1)) if m else None


_LECTURA_RE = re.compile(r"^(?:\d{1,3}(?:,\d{3})+|\d{3,7})$")

# «Odómetro Versa Acero 153738 km», «153,738 km del versa acero».
_RE_KM_TEXTO = re.compile(
    r"\b(?:odometero|odometro|odómetro|kilometraje|kilometros|kilómetros|km)\b",
    re.I)
_RE_NUM_KM = re.compile(r"\b\d{1,3}(?:,\d{3})+\b|\b\d{3,7}\b")
_PALABRAS_KM = frozenset((
    "odometro", "odómetro", "odometero", "kilometraje", "kilometros",
    "kilómetros", "km",
    "el", "la", "los", "las", "de", "del", "al", "mi", "mis", "auto", "carro",
    "vehiculo", "vehículo", "marca", "modelo", "es", "son", "esta", "está",
    "tiene", "marcó", "marco", "registra", "registrar", "pon", "ponle",
    "para", "con", "en", "y", "son", "van", "lleva", "lectura", "actual",
    "actuales", "numero", "número",
))


def _lectura_con_vehiculo(crudo):
    """
    Interpreta una lectura con nombre de auto.

    Devuelve `(kilometros, texto_vehiculo)` o `(None, "")`. Exige una palabra
    de kilómetros y que el mensaje no sea una pregunta; así «¿cuántos km tiene
    el versa?» no se guarda como lectura.
    """
    texto = str(crudo or "").strip()
    if not texto or "?" in texto:
        return None, ""
    bajo = _normalizar(texto)
    if not _RE_KM_TEXTO.search(bajo):
        return None, ""
    if any(p in bajo.split() for p in ("cuanto", "cuantos", "cuánto", "cuántos",
                                       "cual", "cuál", "cuando", "cuándo")):
        return None, ""
    numeros = _RE_NUM_KM.findall(texto)
    if not numeros:
        return None, ""
    crudo_num = numeros[0].replace(",", "")
    if not (3 <= len(crudo_num) <= 7):
        return None, ""
    try:
        lectura = int(crudo_num)
    except ValueError:
        return None, ""
    vehiculo = []
    for palabra in re.findall(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]+", texto):
        if _normalizar(palabra) in _PALABRAS_KM:
            continue
        vehiculo.append(palabra)
    return lectura, " ".join(vehiculo).strip()[:60]


def _lectura_kilometros(crudo):
    """
    Lectura de odometro escrita como numero solo: de 3 a 7 cifras, con o sin
    comas. `179679`, `179,679` y `1,234` cuentan; `2` (opcion del menu) y
    `12345678` no.
    """
    txt = str(crudo or "").strip()
    if not _LECTURA_RE.match(txt):
        return None
    digitos = txt.replace(",", "")
    if not (3 <= len(digitos) <= 7):
        return None
    return int(digitos)


def _cabe(texto, frase):
    """True si agregar la frase deja la respuesta dentro de `MAX_RESPUESTA`."""
    return bool(frase) and len(texto) + len(frase) + 2 <= MAX_RESPUESTA


def _respuesta_correo(norm, crudo, persona, conn, permitido=True):
    """
    Búsqueda de correos en Mailbox, solo en las cuentas del usuario.

    Devuelve None si el mensaje no pide buscar correo. Si pide, contesta con
    los resultados o con la razón por la que no hay.
    """
    if not persona or not permitido:
        return None
    claves = ("correo", "correos", "mail", "bandeja", "mensaje de")
    if not any(_contiene(norm, (k,)) for k in claves):
        return None
    # La consulta es lo que queda al quitar las palabras de la orden.
    consulta = norm
    for palabra in ("busca", "buscar", "busquen", "muestrame", "muestra",
                    "correos", "correo", "mail", "bandeja", "de", "del",
                    "sobre", "que", "me", "mando", "enviaron", "tengo",
                    "hay", "algun", "algún"):
        consulta = re.sub(r"\b" + re.escape(palabra) + r"\b", " ", consulta)
    consulta = " ".join(consulta.split())
    if len(consulta) < 3:
        return ("Dime qué buscar: por ejemplo «correos de Fersinsa» o "
                "«correos de facturas de octubre».")
    try:
        import wa_correo
        filas = wa_correo.buscar(persona.get("id"), consulta, limite=5,
                                 conn=conn)
    except Exception as exc:
        print(f"[wa_bot] sin búsqueda de correo: {exc}")
        return "No pude consultar el correo en este momento; intenta más tarde."
    if not filas:
        return (f"No encontré correos de «{consulta}» en las cuentas a las que "
                "tienes acceso.")
    lineas = []
    for i, f in enumerate(filas, 1):
        fecha = str(f.get("fecha") or "")[:10]
        lineas.append(f"{i}. {fecha} · {f.get('de', '')} · {f.get('asunto', '')}"
                      f"\n   {(f.get('fragmento') or '')[:140]}")
    return ("Estos son los correos que encontré:\n" + "\n".join(lineas))


# Búsqueda en el repositorio de archivos (HUB_FileIndex). Las frases van
# normalizadas: `_contiene` compara por palabra completa sobre `norm`.
FRASES_ARCHIVO = (
    "busca el archivo", "busca los archivos", "busca un archivo",
    "busca archivo", "buscar el archivo", "buscar archivo",
    "busca el documento", "busca los documentos", "busca un documento",
    "buscar el documento", "busca el manual", "busca los manuales",
    "buscar el manual", "busca el pdf", "busca los pdf", "buscar el pdf",
    "en el repositorio", "en repositorio", "del repositorio",
    "donde esta el archivo", "donde estan los archivos",
    "donde esta el documento", "donde esta el manual",
)

# Palabras que forman la orden y no la consulta.
PALABRAS_ORDEN_ARCHIVO = (
    "busca", "buscar", "buscame", "busquen", "encuentra", "encuentrame",
    "localiza", "localizame", "muestrame", "muestra", "dime", "sabes",
    "tienes", "hay", "donde", "esta", "estan", "queda", "quedan",
    "archivo", "archivos", "documento", "documentos", "manual", "manuales",
    "pdf", "pdfs", "repositorio", "carpeta", "el", "la", "los", "las",
    "un", "una", "unos", "unas", "de", "del", "al", "en", "que", "se",
    "llama", "llamada", "llamado", "favor", "por", "me", "puedes",
    "podrias", "ayudame", "ayuda", "comparte", "comparteme", "mandame",
    "enviame",
)

REPOSITORIO_URL = "https://field.ecc-sa.com.mx/repositorio?buscar="
MAX_ARCHIVOS = 5
LARGO_NOMBRE_ARCHIVO = 55
LARGO_CARPETA_ARCHIVO = 45


def _consulta_archivo(norm):
    """La consulta es lo que queda al quitar las palabras de la orden."""
    consulta = norm
    for frase in FRASES_ARCHIVO:
        consulta = consulta.replace(frase, " ")
    for palabra in PALABRAS_ORDEN_ARCHIVO:
        consulta = re.sub(r"\b" + re.escape(palabra) + r"\b", " ", consulta)
    return " ".join(consulta.split())


def _recorte(texto, largo):
    """Texto en una linea, recortado con puntos suspensivos."""
    txt = " ".join(str(texto or "").split())
    return txt if len(txt) <= largo else txt[:largo - 1].rstrip() + "…"


def _lista_archivos(filas, consulta):
    """
    Lista numerada con hasta `MAX_ARCHIVOS` resultados, el enlace a Field y,
    si no cabe todo, «y N más». Nunca pasa de `MAX_RESPUESTA`.
    """
    cabecera = "Encontré esto en el repositorio:"
    enlace = "Ver en Field: " + REPOSITORIO_URL + quote(
        _recorte(consulta, 40), safe="")
    lineas = []
    for i, f in enumerate(filas[:MAX_ARCHIVOS], 1):
        partes = [_recorte(f.get("nombre"), LARGO_NOMBRE_ARCHIVO),
                  _recorte(str(f.get("carpeta") or "").lstrip("/"),
                           LARGO_CARPETA_ARCHIVO),
                  str(f.get("fecha") or "")]
        lineas.append(f"{i}. " + " · ".join(p for p in partes if p))

    while True:
        restantes = len(filas) - len(lineas)
        cuerpo = list(lineas)
        if restantes > 0:
            cuerpo.append(f"y {restantes} más")
        texto = "\n".join([cabecera] + cuerpo + [enlace])
        if len(texto) <= MAX_RESPUESTA or not lineas:
            return texto
        lineas.pop()


def _respuesta_archivos(norm, persona, conn, permitido=True):
    """
    Búsqueda de archivos del repositorio, solo para personal registrado.

    Devuelve None si el mensaje no pide buscar un archivo. Si pide, contesta
    con los resultados o con la razón por la que no hay.
    """
    if not persona or not permitido:
        return None
    if not _contiene(norm, FRASES_ARCHIVO):
        return None
    consulta = _consulta_archivo(norm)
    if len(consulta) < 3:
        return ("Dime qué archivo buscar: por ejemplo «busca el manual del "
                "PLC» o «dónde está el archivo de Siemens».")
    try:
        import wa_archivos
        filas = wa_archivos.buscar(persona.get("id"), consulta,
                                   limite=MAX_ARCHIVOS, conn=conn)
    except Exception as exc:
        print(f"[wa_bot] sin búsqueda en el repositorio: {exc}")
        return ("No pude consultar el repositorio en este momento; "
                "intenta más tarde.")
    if not filas:
        return f"No encontré archivos de «{consulta}» en el repositorio."
    return _lista_archivos(filas, consulta)


def _registrar_sin_respuesta(persona, chat_id, crudo, conn):
    """Apunta la pregunta que quedó sin respuesta (fase 4) y su métrica."""
    if not persona or persona.get("id") is None:
        return
    try:
        import wa_ia
        wa_ia.registrar_pregunta(crudo, persona.get("id"), "",
                                 resuelta=False, conn=conn, chat_id=chat_id)
    except Exception as exc:
        print(f"[wa_bot] no se registró la pregunta: {exc}")
    try:
        import wa_metricas
        wa_metricas.registrar(conn=conn, id_usuario=persona.get("id"),
                              modo="reglas", pregunta=True, respondida=False,
                              escalada=True, ia_ok=False,
                              detalle="sin intencion")
    except Exception as exc:
        print(f"[wa_bot] no se registró la métrica: {exc}")


def _respuesta_ia(crudo, persona, chat_id, conn, permitido=True):
    """Fase 2: IA con herramientas. None si no hay respuesta segura."""
    if not persona or not permitido:
        return None
    try:
        import wa_ia
        if not wa_ia.disponible(conn=conn):
            return None
        contexto = ""
        try:
            import wa_memoria
            contexto = wa_memoria.resumen(chat_id, conn=conn)
        except Exception:
            contexto = ""
        return wa_ia.responder(crudo, persona, contexto=contexto, conn=conn)
    except Exception as exc:
        print(f"[wa_bot] sin IA de respaldo: {exc}")
        return None


def _respuesta_sin_intencion(nombre, norm, kb):
    """
    Mensaje que no se entiende.

    Primero se intenta reconocer el TEMA por palabras clave: si se alcanza, se
    dice que se entendio y, si hay responsable en `wa_bot_rutas`, se ofrece su
    nombre y telefono. Nunca se contesta un dato que no esta confirmado ni se
    inventa nada. Si no hay tema, se admite y se muestra el menu.
    """
    etiqueta, ruta = _tema_fallback(norm)
    quien = f"{nombre}, " if nombre else ""

    if etiqueta:
        texto = (f"{quien}entiendo que preguntas por {etiqueta}. No tengo ese "
                 "dato confirmado y no te lo voy a inventar.")
        items = _resolver_ruta(ruta, kb) if ruta else []
        if items:
            texto += f" Te canalizo con {_frase_responsables(items, kb)}."
        return texto

    if nombre:
        return (f"{quien}no entendí ese mensaje. Esto es lo que puedo hacer:\n\n"
                f"{MENU_INTERNO}")
    return f"No entendí ese mensaje.\n\n{MENU}"


def _respuesta_insulto(persona, norm, kb, conn=None, permitido=True):
    """
    Respuesta a un registrado que insulta al bot: reconocimiento seco y, si se
    puede, un roast con un hecho propio. Devuelve None cuando hay que
    canalizar neutro (tres o mas ausencias seguidas).

    `permitido=False` (kb inyectado sin conexion, es decir una prueba) evita
    tocar la base: sale solo el reconocimiento.
    """
    datos = None
    if permitido:
        try:
            datos = wa_persona.hechos(persona.get("id"), conn=conn)
        except Exception as exc:
            print(f"[wa_bot] sin hechos para el roast: {exc}")
    if isinstance(datos, dict) and datos.get("ausencias_seguidas"):
        return None

    con_roast = _sarcasmo_activo(kb)
    if con_roast and not wa_persona.roast_disponible(persona.get("id"), conn=conn):
        # Ya se usó el roast del día: se acepta la queja sin repetir el chiste.
        con_roast = False

    texto = wa_persona.respuesta_insulto(persona, datos, norm,
                                         con_roast=con_roast)
    if con_roast:
        wa_persona.marcar_roast(persona.get("id"), conn=conn)
    if len(texto) > MAX_RESPUESTA:
        texto = wa_persona.respuesta_insulto(persona, datos, norm,
                                             con_roast=False)
    return texto


def _respuesta_opcion(opcion, kb, ahora):
    if opcion == 1:
        return _respuesta_horario(kb, ahora)
    if opcion == 2:
        return _respuesta_direccion(kb)
    if opcion == 3:
        return _respuesta_telefonos(kb)
    if opcion == 4:
        return _respuesta_servicios(kb)
    return _respuesta_canalizar(kb, "default")


def _volt_frase(chat_id, telefono, texto, kb, conn, permitido):
    """
    El parrafo suelto de Volt, o "". Se calla igual que el sarcasmo: urgencias,
    facturas, cobranza, grupos y desconocidos. Volt es un adorno: cualquier
    fallo devuelve "" y el dato se manda igual.
    """
    if not permitido:
        return ""
    if chat_id and str(chat_id).strip().endswith("@g.us"):
        return ""
    norm = _normalizar(texto)
    if _es_urgente(norm) or _tema(norm) in ("facturas", "cobranza"):
        return ""
    if kb is None:
        try:
            kb = cargar_kb()
        except Exception:
            return ""
    persona = _identificar(telefono, kb)
    if not persona or not persona.get("id"):
        return ""
    try:
        return str(wa_volt.mensaje(persona["id"], conn=conn) or "")
    except Exception as exc:
        print(f"[wa_bot] sin Volt: {exc}")
        return ""


def _respuesta_privada(chat_id, telefono, texto, kb=None, conn=None):
    """
    Respuesta para una pregunta por la vida privada de otra persona, o None.

    Va ANTES de las intenciones y del fallback: no se confirma, no se niega y
    no se bromea sobre la persona. La insistencia del dia se cuenta en
    `HUB_WaRecordatorios`; con `kb` inyectado y sin `conn` no se abre la base
    (y entonces es la primera vez, sin contar).
    """
    if chat_id and str(chat_id).strip().endswith("@g.us"):
        return None
    if texto is None:
        return None

    norm = _normalizar(texto)
    if not norm or not wa_privacidad.es_privado(norm):
        return None

    # Sin base no se cuenta la insistencia: se contesta como primera vez.
    con_base = kb is None or conn is not None
    if kb is None:
        kb = cargar_kb()

    persona = _identificar(telefono, kb)
    if not persona:
        # Desconocido: formal, sin nombre y sin chiste.
        return wa_privacidad.respuesta("", norm)

    veces = 0
    if con_base:
        try:
            veces = wa_privacidad.registrar(persona.get("id"), conn)
        except Exception as exc:
            print(f"[wa_bot] no se pudo contar la insistencia: {exc}")

    sujeto = _persona_mencionada(norm, kb)
    sujeto = _nombre_pila(sujeto.get("nombre")) if sujeto else ""
    responsables = _frase_responsables(_resolver_ruta("default", kb), kb)
    return wa_privacidad.respuesta(
        _nombre_pila(persona.get("nombre")), norm, max(0, veces - 1),
        persona=sujeto, responsables=responsables)


def responder(chat_id, telefono, texto, kb=None, ahora=None, conn=None):
    """
    Devuelve la respuesta para un mensaje entrante, o None si no hay que
    contestar. No envia nada y no toca la base si recibe `kb` y `conn`.

    Primero deciden las reglas (`_responder_reglas`); al final, y solo si el
    dueno prendio `wa_bot_ia`, `wa_redaccion.mejorar` pule el texto. Si la IA
    falla o cambia un dato, sale el texto de las reglas: el bot nunca se queda
    mudo por la redaccion.

    Despues de la redaccion se agrega, en un parrafo aparte, la frase suelta de
    Volt (`wa_volt`). Esa frase NO pasa por la IA: es chiste propio y la IA
    podria suavizarlo hasta dejarlo en nada. Si no cabe en los 800 caracteres,
    no se agrega.
    """
    permitido_volt = kb is None or conn is not None

    # Vida privada ajena: va antes que todo lo demas y sin IA ni humor propio.
    privada = _respuesta_privada(chat_id, telefono, texto, kb, conn)
    if privada is not None:
        return privada

    # Comandos de cámara / GIF (antes de todo lo demás para respuesta inmediata)
    camara = wa_camaras.procesar_comando_camara(texto)
    if camara:
        ok, resultado, mimetype = wa_camaras.ejecutar_comando_camara(camara)
        if ok:
            # Devolver tupla para que el webhook la detecte como imagen/GIF
            return (True, resultado, mimetype)
        else:
            # Error: devolver mensaje de texto con el error
            return resultado

    respuesta = _responder_reglas(chat_id, telefono, texto, kb=kb, ahora=ahora,
                                  conn=conn)
    if respuesta is None:
        return None
    # Si la respuesta ya la escribió la IA, no se vuelve a llamar a otro modelo
    # para "pulirla": era el doble de llamadas y de latencia.
    try:
        import wa_ia
        ya_redactada = wa_ia.consumir_bandera()
    except Exception:
        ya_redactada = False
    if ya_redactada:
        texto_final = respuesta
    else:
        try:
            texto_final = wa_redaccion.mejorar(respuesta, kb)
        except Exception:
            texto_final = respuesta

    frase = _volt_frase(chat_id, telefono, texto, kb, conn, permitido_volt)
    if _cabe(texto_final, frase):
        return f"{texto_final}\n\n{frase}"
    return texto_final


FRASES_OTRA_CONSULTA = (
    "busca correos", "busca el correo", "busca correo",
    "correos de", "correo de", "bandeja de",
    # Reglas temporales de correo: interrumpen la acción en curso y empiezan
    # su propio flujo, igual que una búsqueda nueva.
    "notificame el proximo correo", "avisame cuando llegue un correo",
    "notificame los correos", "mis reglas de correo",
    "cancela la regla de",
)


def pide_otra_consulta(texto):
    """
    True si el mensaje pide una consulta distinta a la acción en curso.

    Sirve para que un ticket o un vale a medias no se trague «busca el manual
    del PLC»: la acción se cancela y el bot contesta la consulta nueva. Solo
    cuentan frases inequívocas; un nombre de cliente o un motivo no caen aquí.
    """
    norm = _normalizar(texto)
    if not norm:
        return False
    if _contiene(norm, FRASES_ARCHIVO):
        return True
    if _es_presencia_global(norm) or _es_presencia_personal(norm):
        return True
    if _es_resumen_pendientes(norm):
        return True
    if _pide_menu(norm):
        return True
    if _contiene(norm, FRASES_OTRA_CONSULTA):
        return True
    # «mi último vale», «mi perfil», «estado del reporte RS-00114»: son
    # consultas, no la respuesta que la accion en curso esta esperando.
    if _es_consulta_datos_propios(norm):
        return True
    return False


# Palabras que no piden nada: si el mensaje es solo cortesía, no se gasta IA.
CORTESIA = frozenset((
    "gracias", "muchas", "mil", "ok", "okay", "va", "sale", "perfecto",
    "entendido", "de", "acuerdo", "adios", "hasta", "luego", "buenas",
    "noches", "dia", "dias", "tardes", "nos", "vemos", "bien",
))


def _solo_cortesia(norm):
    """True si el mensaje completo es «gracias», «ok», «hasta luego», etc."""
    palabras = re.sub(r"[^\w\s]", " ", norm).split()
    return 0 < len(palabras) <= 4 and all(p in CORTESIA for p in palabras)


def _pide_menu(norm):
    """True si pide el menú («menú», «ayuda», «qué puedes hacer»)."""
    if norm in ("menu", "comandos", "opciones", "ayuda"):
        return True
    return any(frase in norm for frase in FRASES_MENU)


def _respuesta_menu_expirado(nombre):
    quien = f", {nombre}" if nombre else ""
    return (f"Ups{quien}. Tardaste más de 10 minutos y mi memoria del menú ya "
            "se borró. Dura lo mismo que el café de la oficina: menos de lo "
            "que promete. Escribe «menú» otra vez y finge que nunca pasó.")


def _respuesta_cortesia(nombre):
    quien = f", {nombre}" if nombre else ""
    return (f"Con gusto{quien}. Si necesitas otra cosa, aquí andamos.")


def _pide_vale(norm):
    """True si el mensaje pide levantar un vale (lo decide el módulo)."""
    try:
        import wa_vales_solicitud
        return wa_vales_solicitud.pide(norm)
    except Exception:
        return False


def _vale_en_curso(chat_id):
    """True si el chat tiene una solicitud de vale a medias."""
    try:
        import wa_vales_solicitud
        return wa_vales_solicitud.en_curso(chat_id)
    except Exception:
        return False


def _atender_solicitud_vale(chat_id, telefono, texto, persona, conn):
    """
    Da un turno a la solicitud de vale por WhatsApp.

    Devuelve el texto de la acción o None si no hay nada que atender. Un
    fallo del módulo no puede tumbar el bot: se registra y se sigue.
    """
    try:
        import wa_vales_solicitud
        if pide_otra_consulta(texto):
            wa_vales_solicitud.cancelar(chat_id, conn)
            return None
        return wa_vales_solicitud.atender(
            {"chat_id": chat_id, "telefono": telefono, "texto": texto},
            persona=persona, conn=conn)
    except Exception as exc:
        print(f"[wa_bot] la solicitud de vale fallo y se ignora: {exc}")
        return None


def _atender_correo_reglas(chat_id, telefono, texto, persona, conn,
                           permitido=True):
    """
    Da un turno a las reglas temporales de aviso de correo.

    Es una acción de `wa_correo_intents`: crear, listar o cancelar una regla
    `NOTIFICAR_WA` del propio usuario. Devuelve None si el mensaje no habla de
    eso. Un fallo del módulo no puede tumbar el bot.
    """
    if not persona or not persona.get("id") or not permitido:
        return None
    try:
        import wa_correo_intents
        return wa_correo_intents.atender(
            {"chat_id": chat_id, "telefono": telefono, "texto": texto},
            persona=persona, conn=conn)
    except Exception as exc:
        print(f"[wa_bot] la regla de correo falló y se ignora: {exc}")
        return None


def _responder_reglas(chat_id, telefono, texto, kb=None, ahora=None, conn=None):
    """
    Motor de reglas: decide QUE contestar. Sin IA.

    Con `kb` inyectado y sin `conn` no se abre la base: es lo que promete el
    contrato ("no toca la base si recibe kb") y lo que permite probarlo sin SQL
    Server. La unica excepcion es una lectura de kilometros de alguien
    registrado, porque guardarla es justo lo que pidio.
    """
    # Grupos: el webhook ya los filtra, pero el motor tambien se cuida.
    if chat_id and str(chat_id).strip().endswith("@g.us"):
        return None
    if texto is None:
        return None

    crudo = str(texto).strip()
    if not crudo:
        return None
    norm = _normalizar(crudo)
    if not _con_contenido(norm):
        return None

    kb_propia = kb is None
    # `con_base` se calcula ANTES de cargar la kb: despues, `kb` ya no es None
    # y la condicion `kb is None or conn is not None` daba False aunque el
    # llamador no hubiera inyectado nada (la busqueda de archivos se saltaba).
    con_base = kb_propia or conn is not None
    if kb is None:
        kb = cargar_kb()
    persona = _identificar(telefono, kb)
    nombre = _nombre_pila(persona.get("nombre")) if persona else ""

    # Cliente identificado por su teléfono (HUB_ClientesWhatsapp). Solo cambia
    # el trato: no se le abre ninguna consulta interna ni dato de la empresa.
    cliente = None
    if not persona and con_base:
        try:
            import wa_clientes
            cliente = wa_clientes.por_telefono(telefono, conn)
        except Exception as exc:
            print(f"[wa_bot] sin identificación de cliente: {exc}")

    # Un mensaje enorme no se intenta interpretar: se pide un resumen.
    if len(crudo) > MAX_ENTRADA:
        if nombre:
            return (f"{nombre}, tu mensaje es muy largo. "
                    "¿Me lo resumes en una o dos líneas, por favor?")
        return ("Tu mensaje es muy largo. "
                "¿Me lo resumes en una o dos líneas, por favor?")

    # Insulto o burla al bot. El registrado recibe reconocimiento seco y, si se
    # puede, un roast con sus datos; al externo se le contesta formal y se le
    # canaliza. Urgencia, factura/cobranza y ausencias seguidas van neutro.
    if wa_persona.es_insulto(norm):
        tema = _tema(norm)
        if _es_urgente(norm) or tema in ("facturas", "cobranza"):
            return _respuesta_canalizar(kb, tema or "default")
        if not persona:
            return _respuesta_canalizar(
                kb, tema or "default", prefijo="Entiendo la molestia;")
        respuesta = _respuesta_insulto(
            persona, norm, kb, conn, permitido=kb_propia or conn is not None)
        if respuesta:
            return respuesta
        return _respuesta_canalizar(kb, tema or "default")

    # Solicitud de un vale de gasolina: escribe en HUB_SolicitudVales igual
    # que Field (`wa_vales_solicitud`). Va antes de la lectura del odometro
    # porque, mientras el flujo pide el monto, "500" son pesos y no
    # kilometros. Con `kb` inyectado y sin conexion solo se atiende cuando el
    # mensaje pide la solicitud: las pruebas del motor no abren la base.
    if persona and (kb_propia or conn is not None or _pide_vale(norm)
                    or _vale_en_curso(chat_id)):
        vale = _atender_solicitud_vale(chat_id, telefono, crudo, persona, conn)
        if vale:
            return vale

    # Número elegido del menú recién mostrado. Va antes del odómetro para que
    # un «1» no se guarde como kilómetros.
    elegido = wa_menu.tomar(chat_id, crudo)
    if elegido:
        ambito, numero = elegido
        if ambito == "expirado":
            if persona:
                return _respuesta_menu_expirado(nombre)
            return ("Se me acabó la memoria del menú. Escribe «menú» otra vez "
                    "y seguimos.")
        if ambito == "interno" and persona:
            if numero == 9:
                return ("Galería de fotos (photo-gallery):\n\n"
                        "Escribe «menu fotos» y elige *subir* para enviar fotos.\n"
                        "El bot te pregunta qué es cada foto: reporte, vale o evidencia.\n"
                        "Para ver álbumes: escribe «albumes».\n"
                        "Ver galería: https://photos.ecc-sa.com.mx")
            frase = MENU_ACCIONES.get(numero)
            if frase:
                return _responder_reglas(chat_id, telefono, frase, kb=kb,
                                         ahora=ahora, conn=conn)
            return MENU_DETALLE.get(numero, MENU_INTERNO)
        if ambito == "publico":
            return _respuesta_opcion(numero, kb, ahora)

    # Un numero solo es la lectura del odometro de un usuario registrado. Va
    # antes que el menu: escribir "179679" no es pedir informacion.
    if persona:
        lectura, vehiculo_texto = _lectura_con_vehiculo(crudo)
        if lectura is not None:
            return _respuesta_lectura(lectura, persona, kb, conn,
                                      vehiculo_texto=vehiculo_texto or None)
        lectura = _lectura_kilometros(crudo)
        if lectura is not None:
            return _respuesta_lectura(lectura, persona, kb, conn)

    # Sarcasmo con hechos propios, diferido: solo se pide si se va a usar.
    obtener = _sarcasmo_diferido(persona, kb, conn,
                                 permitido=kb_propia or conn is not None)

    # Cortesía sin pregunta («gracias», «ok», «hasta luego»): no necesita IA.
    if _solo_cortesia(norm):
        return _respuesta_cortesia(nombre)

    # Menú: el completo solo para registrados; al externo, el público.
    if _pide_menu(norm):
        if persona:
            wa_menu.marcar(chat_id, "interno")
            return MENU_INTERNO
        wa_menu.marcar(chat_id, "publico")
        return MENU

    # Opcion numerica del menu.
    opcion = _opcion_menu(norm)
    if opcion is not None:
        return _con_humor(_respuesta_opcion(opcion, kb, ahora), persona, norm,
                          None, obtener=obtener)

    persona_nombrada = _persona_mencionada(norm, kb)

    # Presencia por red: informacion de oficina, no datos personales. Cualquier
    # registrado puede preguntar; se cita la fuente y la hora.
    if persona:
        if _es_presencia_global(norm):
            return _respuesta_presencia(conn, ahora)
        if persona_nombrada and _es_presencia_personal(norm):
            return _respuesta_presencia(conn, ahora, persona_nombrada)

    # Consultas internas de solo lectura: solo para personal registrado. Si no
    # hay consulta clara, se sigue el flujo general del bot. Los vales de otra
    # persona se revisan antes: la consulta propia los contestaria como si
    # fueran de quien pregunta.
    if persona:
        otro = _persona_ajena_vales(norm, persona, kb)
        if otro is not None:
            return _respuesta_vales_ajenos(persona, otro, kb, conn)

        # Un dato concreto pedido con una frase propia («mi último vale»,
        # «mi perfil», «estado del reporte RS-00114», «kilometraje») se contesta
        # con el registro y su enlace. Va antes de `wa_consultas` porque esa
        # contesta listas; aqui se pide un registro. Y va despues de los vales
        # ajenos, que son el unico caso de privacidad de otro usuario.
        propio = _respuesta_datos_propios(norm, persona, conn,
                                          permitido=con_base)
        if propio:
            return _con_humor(propio, persona, norm, _tema(norm),
                              obtener=obtener)

        consulta = wa_consultas.responder(norm, persona.get("id"), conn=conn)
        if consulta:
            return _con_humor(consulta, persona, norm, _tema(norm),
                              obtener=obtener)

        # Resumen de lo que le falta hoy. Va despues de las consultas internas
        # para que «mis vales pendientes» siga contestando solo los vales.
        if _es_resumen_pendientes(norm):
            return wa_pendientes.resumen(persona.get("id"), conn=conn)

        # Búsqueda en el repositorio de archivos (HUB_FileIndex). Va antes de
        # la IA y del fallback: si el mensaje pide un archivo, la respuesta es
        # la lista, no una redacción libre.
        archivos = _respuesta_archivos(
            norm, persona, conn, permitido=con_base)
        if archivos:
            return archivos

    # Reglas temporales de aviso de correo (crear, listar, cancelar). Va antes
    # de la búsqueda de correo porque esa se dispara con la palabra «correo» y
    # se tragaría «notifícame el próximo correo de …».
    if persona:
        regla_correo = _atender_correo_reglas(
            chat_id, telefono, crudo, persona, conn, permitido=con_base)
        if regla_correo:
            return regla_correo

    # Búsqueda de correo en Mailbox, solo cuentas del usuario.
    if persona:
        correo = _respuesta_correo(norm, crudo, persona, conn,
                                    permitido=con_base)
        if correo:
            return correo

    tema = _tema(norm)

    # Nunca: precios, cotizaciones, datos de otros clientes, info interna.
    if _es_prohibido(norm):
        return _respuesta_canalizar(
            kb, tema or "default", prefijo="No puedo compartir eso;")

    if persona_nombrada and _contiene(norm, INTENCIONES["canalizar"]):
        items = [(str(persona_nombrada.get("nombre") or "").strip(),
                  str(persona_nombrada.get("telefono") or "").strip())]
        return f"Te canalizo con {_frase_responsables(items, kb)}."
    if persona_nombrada and _contiene(norm, INTENCIONES["telefonos"]):
        return _con_humor(_respuesta_telefonos(kb, persona_nombrada), persona,
                          norm, tema, obtener=obtener)

    if _contiene(norm, INTENCIONES["horario"]):
        cuerpo = _respuesta_horario(kb, ahora)
    elif _contiene(norm, INTENCIONES["direccion"]):
        cuerpo = _respuesta_direccion(kb)
    elif _contiene(norm, INTENCIONES["servicios"]):
        cuerpo = _respuesta_servicios(kb)
    elif _contiene(norm, INTENCIONES["telefonos"]):
        cuerpo = _respuesta_telefonos(kb)
    elif _contiene(norm, INTENCIONES["canalizar"]):
        cuerpo = _respuesta_canalizar(kb, tema or "default")
    elif persona and _contiene(norm, INTENCIONES["saludo"]):
        cuerpo = _saludo_registrado(nombre)
    elif _contiene(norm, INTENCIONES["saludo"]):
        if cliente:
            contacto = str(cliente.get("contacto") or cliente.get("nombre") or "").strip()
            return (f"Buen día{f', {contacto}' if contacto else ''}. Soy Volt, "
                    "el asistente de ECCSA. ¿En qué te puedo ayudar?")
        return _saludo_desconocido()      # desconocido: formal y sin chiste
    elif tema:
        ia = _respuesta_ia(crudo, persona, chat_id, conn,
                           permitido=con_base)
        if ia:
            return ia
        cuerpo = _respuesta_canalizar(kb, tema)
    else:
        # No se entendio: primero la IA con herramientas; si no hay respuesta
        # segura, se dice, se reconoce el tema si se alcanzo y se ofrece
        # responsable o menu. Nunca se inventa un dato.
        ia = _respuesta_ia(crudo, persona, chat_id, conn,
                           permitido=con_base)
        if ia:
            return ia
        _registrar_sin_respuesta(persona, chat_id, crudo, conn) if (
            con_base) else None
        return _respuesta_sin_intencion(nombre, norm, kb)

    return _con_humor(cuerpo, persona, norm, tema, obtener=obtener)
