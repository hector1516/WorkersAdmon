"""
Vida privada fuera de las respuestas del bot de WhatsApp
========================================================

Hay preguntas que el bot NO contesta: orientacion sexual, religion, salud,
sueldo ajeno, relaciones, politica o apariencia de otra persona. No se
confirma, no se niega, no se insinua y no se hace chiste sobre esa persona.
Se desvia con humor seco sobre la curiosidad o sobre el propio bot, y si
insiste se canaliza con una persona.

Contrato:

    es_privado(norm) -> bool
    respuesta(nombre, norm, insistencia=0, persona=None, responsables=None) -> str
    insistio(usuario_id, conn=None) -> int
    registrar(usuario_id, conn=None) -> int

- `norm` es el mensaje ya normalizado (minusculas, sin acentos). La deteccion
  es por palabra completa, asi que "feo" no dispara dentro de otra palabra.
- `insistencia` cuenta los avisos de hoy: 0 = primera vez, 1 = segunda,
  2 o mas = ya se canaliza.
- `persona` es de quien se preguntaba (para no inventarla) y `responsables`
  el texto ya resuelto de `wa_bot_rutas` con su telefono publico.
- `registrar` suma un aviso del dia en `HUB_WaRecordatorios`
  (Tipo `PRIVADO`, Clave `privacidad`, IdUsuario, FechaDia) y devuelve el
  total de hoy; `insistio` solo lo lee. `Ok = 0`: no es un recordatorio
  enviado y no gasta el tope diario de `wa_recordatorios`.
- A un desconocido se le contesta formal, sin nombre y sin chiste: el bot no
  sabe con quien habla.

    python -m unittest tests.test_wa_privacidad -v
"""
import re

from tz_mx import now_mx

TIPO = "PRIVADO"
CLAVE = "privacidad"

# Palabra completa, sin acentos (el mensaje ya llega normalizado).
PALABRAS = (
    "gay", "lesbiana", "hetero", "heterosexual", "orientacion",
    "religion", "cristiano", "catolico",
    "sueldo", "cuanto gana", "salario",
    "novia", "novio", "esposa", "esposo", "marido", "pareja",
    "politica", "panista", "morenista",
    "enfermo", "vih", "sida", "depresion",
    "gordo", "feo", "fea", "apariencia", "cuerpo",
)

# Preguntas de trabajo sobre el propio recibo que NO son vida privada ajena:
# "mi sueldo", nomina, recibo y el salario minimo (referencia laboral).
EXCLUYENTES = (
    "nomina", "recibo", "mi sueldo", "mi salario", "salario minimo",
)

FORMAL = "Esa información no la puedo compartir."


def _alternativa(palabras):
    """Regex de palabra completa; los espacios de la frase admiten varios."""
    return "|".join(r"\s+".join(re.escape(parte) for parte in palabra.split())
                    for palabra in palabras)


_PRIVADAS = re.compile(r"\b(?:" + _alternativa(PALABRAS) + r")\b")
_EXCLUYENTES = re.compile(r"\b(?:" + _alternativa(EXCLUYENTES) + r")\b")


def es_privado(norm):
    """
    True si el mensaje pregunta por la vida privada de otra persona.

    Lo que suena a nomina, recibo o salario minimo es consulta de trabajo
    propia: no se trata como pregunta sobre un tercero.
    """
    texto = " ".join(str(norm or "").lower().split())
    if not texto:
        return False
    if _EXCLUYENTES.search(texto):
        return False
    return bool(_PRIVADAS.search(texto))


def _nivel(insistencia):
    try:
        numero = int(insistencia or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, numero)


def respuesta(nombre, norm, insistencia=0, persona=None, responsables=None):
    """
    Lo que se contesta. `nombre` es quien pregunta; sin nombre (desconocido)
    sale la frase formal, sin chiste. `persona` y `responsables` son datos ya
    resueltos: aqui no se inventan.
    """
    nombre = str(nombre or "").strip()
    if not nombre:
        return FORMAL

    nivel = _nivel(insistencia)

    if nivel <= 0:
        quien = str(persona or "").strip()
        if quien and quien != nombre:
            cierre = f"Si te interesa, pregúntale a {quien} en persona."
        else:
            cierre = "Si te interesa, pregúntale directamente."
        return (f"{nombre}, eso no lo sé. Y si lo supiera, no sería algo que yo "
                "ande contando: mi base de datos llega hasta los vales y los "
                "reportes, no a la vida privada de nadie. " + cierre)

    if nivel == 1:
        return ("Va en serio: eso no lo comparto. Si es broma, la dejo pasar; "
                "si sigue, le paso el tema a una persona.")

    contacto = str(responsables or "").strip()
    if contacto:
        return (f"Ya quedó registrado, {nombre}. Te canalizo con {contacto}: "
                "esa persona lo retoma si quieres seguir con el tema.")
    return (f"Ya quedó registrado, {nombre}. Le paso el tema a una persona del "
            "equipo: esa persona lo retoma si quieres seguir con el tema.")


# ─── Insistencia del dia ─────────────────────────────────────────────────────

SQL_LEER = (
    "SELECT Detalle FROM HUB_WaRecordatorios "
    "WHERE Tipo = %s AND Clave = %s AND IdUsuario = %s AND FechaDia = %s"
)

# La clave unica es (Tipo, Clave, IdUsuario, FechaDia): un renglon por dia y
# persona, con el conteo en `Detalle`. Se escribe con MERGE para que dos
# mensajes seguidos no dejen dos renglones ni se pierda una cuenta.
SQL_SUMAR = (
    "MERGE HUB_WaRecordatorios WITH (HOLDLOCK) AS t "
    "USING (SELECT %s AS Tipo, %s AS Clave, %s AS IdUsuario, "
    "              %s AS FechaDia) AS s "
    "ON t.Tipo = s.Tipo AND t.Clave = s.Clave "
    "   AND t.IdUsuario = s.IdUsuario AND t.FechaDia = s.FechaDia "
    "WHEN MATCHED THEN UPDATE SET "
    "    Detalle = CAST(ISNULL(CAST(t.Detalle AS INT), 0) + 1 AS VARCHAR(200)), "
    "    Enviado = GETDATE() "
    "WHEN NOT MATCHED THEN INSERT "
    "    (Tipo, Clave, IdUsuario, FechaDia, Enviado, Ok, Detalle) "
    "    VALUES (s.Tipo, s.Clave, s.IdUsuario, s.FechaDia, GETDATE(), 0, '1');"
)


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


def _leer(conn, usuario_id, dia):
    cur = conn.cursor()
    try:
        cur.execute(SQL_LEER, (TIPO, CLAVE, usuario_id, dia))
        fila = cur.fetchone()
    finally:
        try:
            cur.close()
        except Exception:
            pass
    if not fila:
        return 0
    try:
        return max(0, int(fila[0] or 0))
    except (TypeError, ValueError):
        return 0


def insistio(usuario_id, conn=None):
    """Veces que hoy ya se le desvio el tema (0 si es la primera)."""
    propio = _propio(usuario_id)
    if propio is None:
        return 0
    return _leer(_conexion(conn), propio, now_mx().date())


def registrar(usuario_id, conn=None):
    """
    Suma un aviso del dia y devuelve el total (1 la primera vez). Si el id no
    es de nadie, devuelve 0 sin tocar la base.
    """
    propio = _propio(usuario_id)
    if propio is None:
        return 0
    conn = _conexion(conn)
    dia = now_mx().date()
    cur = conn.cursor()
    try:
        cur.execute(SQL_SUMAR, (TIPO, CLAVE, propio, dia))
        conn.commit()
    finally:
        try:
            cur.close()
        except Exception:
            pass
    return _leer(conn, propio, dia)
