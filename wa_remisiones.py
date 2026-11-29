"""
wa_remisiones.py — consultar y crear remisiones de materiales por WhatsApp
==========================================================================

Una remisión es inmutable: se crea desde una cotización de materiales (CM) con
un snapshot del encabezado y las partidas elegidas, sin precios, y solo se
borra. Este módulo hace por WhatsApp lo mismo que `admon`:

  · consultar una remisión por folio (RM-CM#####-NN) o las de una cotización;
  · crear una remisión desde una CM.

La referencia es `admon/api/routers/cotizaciones.py` (`remision_create`):

  · la cotización tiene que existir;
  · una cotización bloqueada (`Color` 1 o 2) no admite remisiones;
  · al menos una partida con `Cantidad >= 1` y descripción;
  · folio contiguo `RM-CM#####-NN` (total existente + 1);
  · el encabezado se copia de `IndiceMateriales` (IdCliente, Contacto,
    Descripcion, Autor) y `CreadoPor` es quien la crea;
  · el INSERT es el mismo, columna por columna. NO se inventan columnas.

Flujo del alta (una fila de `HUB_BotAcciones` con `Accion = 'remision'`):

    folio de cotización  ->  partidas  ->  resumen + «sí»  ->  se guarda

- Se activa con «crear remisión», «nueva remisión», «remisión de la CM00012».
- «no» / «cancelar» en cualquier paso cancela y no toca la base.
- La confirmación es explícita: sin «sí» no se escribe nada.
- Solo usuarios registrados. En grupos no se atiende.
- Cliente, contacto y descripción salen de la cotización, igual que en Admon.
  Se muestran en el resumen y se pueden corregir con etiquetas
  (`cliente: ...`, `contacto: ...`, `descripcion: ...`), porque una remisión
  con el contacto equivocado se firma a quien no es.

Consulta:
- «remisión RM-CM00012-01» → encabezado, partidas y si está firmada.
- «remisiones de la CM00012» / «remisión de la cotización 12» → lista.
- «dónde firmo la remisión RM-CM00012-01» → enlace a Field.

Contrato:

    atender(datos, persona=None, conn=None) -> str | None
    pide(texto) -> bool
    en_curso(chat_id, conn=None) -> bool
    cancelar(chat_id, conn=None) -> bool

`datos` es lo que arma `panel/wa_webhook._extraer` (`chat_id`, `telefono`,
`texto`, `tipo`). `None` significa "no hay acción": el bot sigue con sus
reglas. Cualquier fallo de base se traga aquí: el mensaje ya quedó guardado y
el webhook tiene que responder 200.

    python -m py_compile wa_remisiones.py
    python -m unittest tests.test_wa_remisiones -v
"""
import json
import re
import unicodedata

from tz_mx import now_mx

ACCION = "remision"

PASO_CAPTURA = "captura"
PASO_CONFIRMAR = "confirmar"
PASO_HECHO = "hecho"
PASO_CANCELADO = "cancelado"
PASO_ERROR = "error"

FINALES = frozenset({PASO_HECHO, PASO_CANCELADO, PASO_ERROR})

# Una conversación a medias de hace más de esto ya no es la misma intención.
VIGENCIA_HORAS = 2

# Mismas reglas que `remision_create` de Admon.
COLORES_BLOQUEADOS = (1, 2)
MAX_PARTIDAS = 50
MAX_CANTIDAD = 100000
MAX_DESCRIPCION = 200
MAX_TEXTO = 1200

ADMON_URL = "https://admon.ecc-sa.com.mx"
FIELD_URL = "https://field.ecc-sa.com.mx"

# ─── Textos (sin emojis) ─────────────────────────────────────────────────────
TEXTO_FOLIO = ("¿De qué cotización de materiales es la remisión? "
               "Escríbeme el folio (por ejemplo CM00012 o 12).")
TEXTO_FOLIO_INVALIDO = ("No entendí el folio. Escríbeme el número de la "
                        "cotización de materiales, por ejemplo CM00012 o 12.")
TEXTO_CM_NO_EXISTE = ("No encontré la cotización {folio} en Admon. "
                      "Revisa el folio y me lo escribes de nuevo.")
TEXTO_CM_BLOQUEADA = ("La cotización {folio} está bloqueada, así que Admon no "
                      "permite crear remisiones de ella. No se guardó nada.")
TEXTO_PARTIDAS = ("Escríbeme las partidas, una por línea, con la cantidad "
                  "primero: «4 tornillos 3/8», «2 cable THW 12».")
TEXTO_PARTIDAS_INVALIDAS = ("No entendí las partidas. Una por línea y con la "
                            "cantidad primero, por ejemplo: «4 tornillos 3/8». "
                            "Si la línea no trae cantidad, se usa 1.")
TEXTO_PARTIDAS_VACIAS = ("La remisión necesita al menos una partida con "
                         "cantidad y descripción, como en Admon. "
                         "No se guardó nada.")
TEXTO_CANCELADO = "Cancelé la remisión. No se guardó nada."
TEXTO_NO_GUARDE = "No pude guardar la remisión: {motivo} No se registró nada."
TEXTO_SIN_INTENCION = ("Puedo consultar una remisión por folio o crearla "
                       "desde una cotización de materiales. "
                       "Escríbeme «remisión RM-CM00012-01» o «crear remisión».")
TEXTO_FIRMA = ("Las remisiones se firman en Field: {field}/remisiones. "
               "La remisión de la que hablas es {folio}.")

AFIRMATIVOS = frozenset({
    "si", "sí", "confirmo", "confirmar", "correcto", "va", "ok", "okay",
    "dale", "adelante", "guardala", "guárdala", "creala", "créala",
})
NEGATIVOS = frozenset({
    "no", "cancelar", "cancela", "cancelalo", "nel", "mejor no",
    "no gracias", "no, gracias",
})

# Verbos de alta. «¿cuántas remisiones?» es consulta y no abre el flujo.
VERBOS = ("crear", "crea", "creo", "generar", "genera", "genero", "levantar",
          "levanta", "sacar", "saca", "hacer", "haz", "nueva", "nuevo",
          "solicitar", "solicito", "necesito", "quiero", "ocupo")
CONSULTA = frozenset({"cuantas", "cuantos", "pendientes", "firmada", "firmadas",
                      "firmar", "firma", "buscar", "busca", "ver", "detalle",
                      "estado", "historial", "lista", "listar", "donde"})

RE_CM = re.compile(r"\bCM[\s\-_]?0*(\d{1,6})\b", re.I)
RE_RM = re.compile(r"\bRM[\s\-_]?CM[\s\-_]?0*(\d{1,6})[\s\-_]?(\d{1,2})\b",
                   re.I)
# «cotización 12», «cotizacion materiales folio 12».
RE_COTIZACION = re.compile(
    r"\bcotizacion(?:es)?(?:\s+de\s+materiales)?\s*(?:folio\s*)?"
    r"(?:numero\s*)?[:#]?\s*0*(\d{1,6})\b", re.I)
# Campos con etiqueta: «contacto: Juan, descripcion: 4 cajas».
RE_ETIQUETA = re.compile(
    r"\b(cliente|contacto|descripcion|descripción)\s*[:=]\s*([^,;\n]+)", re.I)
# «4 tornillos», «2x cable», «4) tornillos», «partida 1: 4 tornillos».
RE_PARTIDA = re.compile(
    r"^\s*(?:partida\s*\d+\s*[:.\-]?\s*)?(\d+)\s*(?:[xX*]\s*)?(.+)$")


def _log(mensaje):
    print(f"[wa_remisiones] {mensaje}", flush=True)


# ─── Utilidades ──────────────────────────────────────────────────────────────
def _normalizar(texto):
    """Minúsculas, sin acentos, espacios colapsados y sin signos al borde."""
    txt = unicodedata.normalize("NFD", str(texto or "").lower())
    txt = "".join(c for c in txt if unicodedata.category(c) != "Mn")
    txt = " ".join(txt.split())
    return txt.strip(" .!¡?¿,;:")


def _texto(valor, limite=MAX_TEXTO):
    txt = str(valor if valor is not None else "").strip()
    return txt[:limite] if txt else ""


def _id_usuario(persona):
    """`HUB_Users.Id` de la persona, o None."""
    if not isinstance(persona, dict):
        return None
    try:
        valor = int(persona.get("id"))
    except (TypeError, ValueError):
        return None
    return valor if valor > 0 else None


def _resolver_persona(telefono):
    """Usuario registrado que escribe desde ese teléfono, o None."""
    try:
        import wa_bot
        return wa_bot.identificar(telefono)
    except Exception as exc:
        _log(f"no se pudo resolver el teléfono: {exc}")
        return None


def persona(telefono):
    """Alias público de la resolución por teléfono (lo usa el webhook)."""
    return _resolver_persona(telefono)


def _whatsapp_activo():
    """Interruptor `canal_whatsapp_activo`; ante cualquier fallo, activo."""
    try:
        import canales
        return canales.activo("whatsapp")
    except Exception:
        return True


def _afirmativo(norm):
    if not norm:
        return False
    if norm in AFIRMATIVOS:
        return True
    return norm.startswith("si ") or norm.startswith("confirmo")


def _es_cancelar(norm):
    return norm in NEGATIVOS or norm.startswith("cancel")


# ─── Intención ───────────────────────────────────────────────────────────────
def _folio_cm(texto):
    """Número de cotización mencionado («CM00012», «cotización 12»), o None."""
    crudo = str(texto or "")
    m = RE_CM.search(crudo)
    if m:
        return int(m.group(1))
    m = RE_COTIZACION.search(crudo)
    if m:
        return int(m.group(1))
    # Al pedir el folio, «12» o «CM 12» a secas son la respuesta.
    m = re.fullmatch(r"\s*(?:cm\s*)?0*(\d{1,6})(?:\s*[.,;])?\s*", crudo, re.I)
    if m:
        return int(m.group(1))
    return None


def _folio_rm(texto):
    """«(CM, NN)» de un folio de remisión mencionado, o None."""
    m = RE_RM.search(str(texto or ""))
    if not m:
        return None
    try:
        return int(m.group(1)), int(m.group(2))
    except (TypeError, ValueError):
        return None


def intencion(texto):
    """
    Qué pide el mensaje: `alta`, `consulta`, `firma` o None.

    Un folio de remisión con verbo de consulta («ver», «buscar», «estado») es
    consulta; el mismo folio sin verbo también, porque pedir un folio no es
    crear nada. Solo los verbos de alta abren el flujo de creación.
    """
    norm = _normalizar(texto)
    if not norm:
        return None
    palabras = set(norm.split())
    if any(p.startswith("firm") for p in palabras):
        if "rm-cm" in norm or RE_RM.search(str(texto or "")):
            return "firma"
        if "remision" in norm or "remisiones" in norm:
            return "firma"
    tiene_remision = bool({"remision", "remisiones"} & palabras)
    tiene_folio = bool(RE_RM.search(str(texto or "")))
    if not (tiene_remision or tiene_folio):
        return None
    if tiene_folio or ("remisiones" in palabras and (
            "de" in palabras or "del" in palabras)):
        return "consulta"
    if CONSULTA & palabras:
        return "consulta"
    if any(verbo in palabras for verbo in VERBOS):
        return "alta"
    # «remisión de la CM00012» ya es intención de alta aunque falte el verbo.
    if tiene_remision and _folio_cm(texto) is not None:
        return "alta"
    return None


def pide(texto):
    """True si el mensaje habla de remisiones (consulta, alta o firma)."""
    return intencion(texto) is not None


# ─── Estado de la conversación ───────────────────────────────────────────────
def _conexion():
    """Conexión compartida del hilo (NO cerrar). Los tests la doblan."""
    import eccsa_db
    return eccsa_db.get_connection()


def _leer_estado(chat_id, conn=None):
    """Fila más reciente del chat para ESTA acción, si sigue viva."""
    conexion = conn if conn is not None else _conexion()
    try:
        cur = conexion.cursor(as_dict=True)
    except TypeError:
        return None
    with cur:
        cur.execute(
            "SELECT TOP 1 Id, ChatId, IdUsuario, Paso, Datos "
            "FROM HUB_BotAcciones WHERE ChatId = %s AND Accion = %s "
            f"AND Actualizado >= DATEADD(HOUR, -{int(VIGENCIA_HORAS)}, GETDATE()) "
            "ORDER BY Id DESC", (chat_id, ACCION))
        fila = cur.fetchone()
    if not fila:
        return None
    paso = str(fila.get("Paso") or "").strip().lower()
    if paso in FINALES:
        return None
    try:
        datos = json.loads(fila.get("Datos") or "{}")
    except Exception:
        datos = {}
    if not isinstance(datos, dict):
        datos = {}
    return {"id": fila.get("Id"), "paso": paso, "datos": datos,
            "chat_id": fila.get("ChatId") or chat_id,
            "id_usuario": fila.get("IdUsuario")}


def _escribir_estado(chat_id, id_usuario, paso, datos, conn=None,
                     estado_id=None):
    """Crea o actualiza la fila del chat. Devuelve su Id (o None)."""
    conexion = conn if conn is not None else _conexion()
    cuerpo = json.dumps(datos or {}, ensure_ascii=False, default=str)
    with conexion.cursor() as cur:
        if estado_id:
            cur.execute(
                "UPDATE HUB_BotAcciones SET Paso = %s, Datos = %s, "
                "Actualizado = GETDATE() WHERE Id = %s",
                (paso, cuerpo, estado_id))
            nuevo = estado_id
        else:
            cur.execute(
                "INSERT INTO HUB_BotAcciones "
                "(ChatId, IdUsuario, Accion, Paso, Datos, Creado, Actualizado) "
                "VALUES (%s, %s, %s, %s, %s, GETDATE(), GETDATE()); "
                "SELECT CAST(SCOPE_IDENTITY() AS INT) AS new_id;",
                (chat_id, id_usuario, ACCION, paso, cuerpo))
            fila = cur.fetchone()
            nuevo = None
            if fila:
                nuevo = fila.get("new_id") if isinstance(fila, dict) else fila[0]
    conexion.commit()
    return nuevo


def _cerrar(estado, paso, resultado, texto, datos, conn):
    """Deja la fila en un paso final y devuelve el texto."""
    datos = dict(datos or {})
    datos["resultado"] = resultado
    datos["cerrado"] = now_mx().strftime("%Y-%m-%d %H:%M")
    try:
        _escribir_estado(estado.get("chat_id"), estado.get("id_usuario"),
                         paso, datos, conn, estado_id=estado.get("id"))
    except Exception as exc:
        _log(f"no se pudo cerrar la acción: {exc}")
    return texto


# ─── Consultas de apoyo ──────────────────────────────────────────────────────

SQL_CM = (
    "SELECT IdCliente, Contacto, Descripcion, Autor, Color "
    "FROM IndiceMateriales WHERE Folio = %s"
)

SQL_RM_POR_FOLIO = (
    "SELECT TOP 1 R.IdRemision, R.FolioRemision, R.FolioCotizacion, "
    "       R.IdCliente, R.Contacto, R.Descripcion, R.CreadoPor, "
    "       R.FechaCreacion, R.IdUsuarioAsignado, U.Nombre, "
    "       CASE WHEN LTRIM(RTRIM(ISNULL(R.FirmaConformidad, ''))) = '' "
    "            THEN 0 ELSE 1 END AS Firmada, R.FechaFirma "
    "FROM IndiceRemisiones R "
    "LEFT JOIN HUB_Users U ON U.Id = R.IdUsuarioAsignado "
    "WHERE R.FolioRemision = %s"
)

SQL_RM_POR_CM = (
    "SELECT R.IdRemision, R.FolioRemision, R.FechaCreacion, "
    "       R.IdUsuarioAsignado, U.Nombre, "
    "       CASE WHEN LTRIM(RTRIM(ISNULL(R.FirmaConformidad, ''))) = '' "
    "            THEN 0 ELSE 1 END AS Firmada "
    "FROM IndiceRemisiones R "
    "LEFT JOIN HUB_Users U ON U.Id = R.IdUsuarioAsignado "
    "WHERE R.FolioCotizacion = %s ORDER BY R.IdRemision DESC"
)

SQL_PARTIDAS = (
    "SELECT Partida, Cantidad, Descripcion FROM RemisionPartidas "
    "WHERE IdRemision = %s ORDER BY Partida"
)

SQL_CONTEO_CM = (
    "SELECT ISNULL(COUNT(*), 0) FROM IndiceRemisiones "
    "WHERE FolioCotizacion = %s"
)

# El INSERT es el de `remision_create` de Admon, columna por columna: el
# encabezado es un snapshot de la CM y no lleva precios.
SQL_INSERT_INDICE = (
    "INSERT INTO IndiceRemisiones "
    "(FolioRemision, FolioCotizacion, IdCliente, Contacto, Descripcion, "
    " Autor, CreadoPor) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s)"
)

SQL_INSERT_PARTIDA = (
    "INSERT INTO RemisionPartidas (IdRemision, Partida, Cantidad, Descripcion) "
    "VALUES (%s, %s, %s, %s)"
)


def _cm(folio, conn=None):
    """Encabezado de la cotización de materiales, o None."""
    conexion = conn if conn is not None else _conexion()
    with conexion.cursor(as_dict=True) as cur:
        cur.execute(SQL_CM, (int(folio),))
        fila = cur.fetchone()
    return dict(fila) if fila else None


def _remision_por_folio(folio, conn=None):
    """Encabezado de una remisión por su folio RM-CM#####-NN, o None."""
    conexion = conn if conn is not None else _conexion()
    with conexion.cursor(as_dict=True) as cur:
        cur.execute(SQL_RM_POR_FOLIO, (str(folio).strip().upper(),))
        fila = cur.fetchone()
    return dict(fila) if fila else None


def _remisiones_de_cm(folio_cm, conn=None):
    """Remisiones creadas desde una cotización (la más nueva primero)."""
    conexion = conn if conn is not None else _conexion()
    with conexion.cursor(as_dict=True) as cur:
        cur.execute(SQL_RM_POR_CM, (int(folio_cm),))
        return [dict(f) for f in cur.fetchall() or []]


def _partidas(id_remision, conn=None):
    """Partidas (Partida, Cantidad, Descripcion) de una remisión."""
    conexion = conn if conn is not None else _conexion()
    with conexion.cursor(as_dict=True) as cur:
        cur.execute(SQL_PARTIDAS, (int(id_remision),))
        return [dict(f) for f in cur.fetchall() or []]


def _siguiente_folio(folio_cm, conn=None):
    """Contador de la CM + 1, igual que Admon: RM-CM#####-NN."""
    conexion = conn if conn is not None else _conexion()
    with conexion.cursor() as cur:
        cur.execute(SQL_CONTEO_CM, (int(folio_cm),))
        fila = cur.fetchone()
    n = int(fila[0] or 0) + 1 if fila else 1
    return f"RM-CM{int(folio_cm):05d}-{n:02d}"


def _insertar(folio_cm, encabezado, partidas, creado_por, conn):
    """
    Inserta encabezado + partidas con el criterio de Admon. Devuelve
    `(id, folio)` y hace commit; si algo falla hace rollback y relanza.
    """
    conexion = conn if conn is not None else _conexion()
    folio_rm = _siguiente_folio(folio_cm, conexion)
    cur = conexion.cursor()
    try:
        cur.execute(SQL_INSERT_INDICE, (
            folio_rm, int(folio_cm),
            str(encabezado.get("IdCliente") or "").strip(),
            str(encabezado.get("Contacto") or "").strip(),
            str(encabezado.get("Descripcion") or "").strip(),
            str(encabezado.get("Autor") or "").strip(),
            str(creado_por or "").strip(),
        ))
        cur.execute("SELECT @@IDENTITY")
        fila = cur.fetchone()
        nuevo = int(fila[0]) if fila and fila[0] else None
        if not nuevo:
            raise RuntimeError("no se obtuvo el id de la remisión")
        for indice, partida in enumerate(partidas, start=1):
            cur.execute(SQL_INSERT_PARTIDA, (
                nuevo, indice, int(partida["cantidad"]),
                str(partida["descripcion"])))
        conexion.commit()
        return nuevo, folio_rm
    except Exception:
        try:
            conexion.rollback()
        except Exception:
            pass
        raise
    finally:
        try:
            cur.close()
        except Exception:
            pass


# ─── Parseo de partidas ──────────────────────────────────────────────────────
def _partidas_de_texto(texto, permitir_sin_cantidad=False):
    """
    Lista `[{cantidad, descripcion}]` desde líneas «4 tornillos 3/8».

    Acepta una por línea o separadas por punto y coma. La cantidad es
    obligatoria en Admon (`cantidad >= 1`); al capturar las partidas, una
    línea sin número usa 1, que es lo mínimo que admite el mismo INSERT. Al
    abrir el flujo (`permitir_sin_cantidad=False`) solo cuentan las líneas con
    cantidad, para no confundir «crear remisión de la CM00012» con una
    partida. Devuelve [] si no hay nada aprovechable.
    """
    crudo = str(texto or "")
    lineas = []
    for trozo in re.split(r"[\n;]+", crudo):
        trozo = trozo.strip(" ·-")
        if trozo:
            lineas.append(trozo)
    salida = []
    for linea in lineas[:MAX_PARTIDAS]:
        m = RE_PARTIDA.match(linea)
        if m:
            try:
                cantidad = int(m.group(1))
            except (TypeError, ValueError):
                continue
            descripcion = _texto(m.group(2), MAX_DESCRIPCION).strip(" ·-)]:")
        elif permitir_sin_cantidad:
            cantidad = 1
            descripcion = _texto(
                re.sub(r"^partida\s*\d+\s*[:.\-]?\s*", "", linea, flags=re.I),
                MAX_DESCRIPCION).strip(" ·-)]:")
        else:
            continue
        if not descripcion or cantidad <= 0:
            continue
        # Una descripción tiene que decir algo: «???» no es una partida.
        if not re.search(r"\w", descripcion, re.UNICODE):
            continue
        salida.append({"cantidad": min(cantidad, MAX_CANTIDAD),
                       "descripcion": descripcion})
    return salida


def _etiquetas(texto):
    """`{cliente, contacto, descripcion}` de lo que venga con etiqueta."""
    datos = {}
    for clave, valor in RE_ETIQUETA.findall(str(texto or "")):
        clave = _normalizar(clave)
        valor = _texto(valor, MAX_DESCRIPCION).strip(" ,;.-")
        if not valor:
            continue
        if clave == "descripcion":
            datos["descripcion"] = valor
        else:
            datos[clave] = valor
    return datos


# ─── Textos de consulta ──────────────────────────────────────────────────────
def _fecha(valor):
    """dd/mm/aaaa de un datetime; cadena vacía si no se puede."""
    try:
        return valor.strftime("%d/%m/%Y")
    except Exception:
        texto = str(valor or "").strip()
        return texto[:10] if texto else ""


def _linea_remision(fila):
    firmada = bool(fila.get("Firmada"))
    estado = "firmada el " + _fecha(fila.get("FechaFirma")) if firmada \
        else "sin firmar"
    asignado = str(fila.get("Nombre") or "").strip()
    if asignado:
        estado += f", asignada a {asignado}"
    return (f"{fila.get('FolioRemision')} · {fila.get('IdCliente') or ''} "
            f"({fila.get('Contacto') or 'sin contacto'}) · "
            f"{_fecha(fila.get('FechaCreacion'))} · {estado}")


def _texto_remision(fila, partidas):
    lineas = [f"Remisión {fila.get('FolioRemision')}",
              f"Cotización: CM{int(fila.get('FolioCotizacion') or 0):05d}",
              f"Cliente: {fila.get('IdCliente') or '(sin cliente)'}"
              f" · Contacto: {fila.get('Contacto') or '(sin contacto)'}"]
    if fila.get("Descripcion"):
        lineas.append(f"Descripción: {fila.get('Descripcion')}")
    if partidas:
        lineas.append(f"Partidas ({len(partidas)}):")
        for p in partidas[:10]:
            lineas.append(f"  {p.get('Partida')}. "
                          f"{p.get('Cantidad')} × {p.get('Descripcion')}")
        if len(partidas) > 10:
            lineas.append(f"  y {len(partidas) - 10} más")
    firmada = bool(fila.get("Firmada"))
    if firmada:
        lineas.append(f"Firmada el {_fecha(fila.get('FechaFirma'))}.")
    else:
        quien = str(fila.get("Nombre") or "").strip()
        lineas.append("Sin firmar" + (f"; asignada a {quien}." if quien else "."))
    folio_cm = int(fila.get("FolioCotizacion") or 0)
    lineas.append(f"Admon: {ADMON_URL}/cotizaciones/{folio_cm}")
    if not firmada:
        lineas.append(f"Field: {FIELD_URL}/remisiones")
    return "\n".join(lineas)


def _consultar(texto, conn):
    """Respuesta de una consulta, o None si no hay nada que mostrar."""
    rm = _folio_rm(texto)
    if rm:
        folio = f"RM-CM{rm[0]:05d}-{rm[1]:02d}"
        try:
            fila = _remision_por_folio(folio, conn)
        except Exception as exc:
            _log(f"no se pudo leer la remisión {folio}: {exc}")
            return "No pude consultar esa remisión en este momento."
        if not fila:
            return (f"No encontré la remisión {folio}. "
                    "Revisa el folio o búscala por su cotización.")
        try:
            partidas = _partidas(fila.get("IdRemision"), conn)
        except Exception as exc:
            _log(f"no se pudieron leer las partidas: {exc}")
            partidas = []
        return _texto_remision(fila, partidas)

    folio_cm = _folio_cm(texto)
    if folio_cm is None:
        return None
    try:
        filas = _remisiones_de_cm(folio_cm, conn)
    except Exception as exc:
        _log(f"no se pudieron leer las remisiones de CM{folio_cm}: {exc}")
        return "No pude consultar esa cotización en este momento."
    if not filas:
        return (f"La cotización CM{folio_cm:05d} no tiene remisiones. "
                f"Puedes crearla escribiendo «crear remisión de la "
                f"CM{folio_cm:05d}».")
    lineas = [f"Remisiones de la cotización CM{folio_cm:05d}:", ""]
    lineas.extend(_linea_remision(f) for f in filas[:10])
    if len(filas) > 10:
        lineas.append(f"y {len(filas) - 10} más en Admon.")
    lineas.append("")
    lineas.append(f"Admon: {ADMON_URL}/cotizaciones/{folio_cm}")
    return "\n".join(lineas)


# ─── Flujo de alta ───────────────────────────────────────────────────────────
def _resumen(datos):
    cm = datos.get("cm") or {}
    cliente = datos.get("cliente") or cm.get("IdCliente") or ""
    contacto = datos.get("contacto") or cm.get("Contacto") or ""
    descripcion = datos.get("descripcion") or cm.get("Descripcion") or ""
    partidas = datos.get("partidas") or []
    lineas = ["Voy a crear esta remisión:", ""]
    lineas.append(f"Cotización: CM{int(datos.get('folio_cm') or 0):05d}")
    lineas.append(f"Cliente: {cliente or '(falta)'}")
    lineas.append(f"Contacto: {contacto or '(falta)'}")
    lineas.append(f"Descripción: {descripcion or '(sin descripción)'}")
    lineas.append(f"Partidas ({len(partidas)}):")
    for indice, partida in enumerate(partidas[:15], start=1):
        lineas.append(f"  {indice}. {partida['cantidad']} × "
                      f"{partida['descripcion']}")
    if len(partidas) > 15:
        lineas.append(f"  y {len(partidas) - 15} más")
    lineas.append("")
    lineas.append("Responde «sí» para crearla o «no» para cancelar. "
                  "Para corregir el encabezado usa "
                  "«contacto: Nombre» o «descripcion: Texto».")
    return "\n".join(lineas)


def _guardar_estado(estado, usuario, paso, datos, conn):
    try:
        _escribir_estado(estado.get("chat_id"), _id_usuario(usuario), paso,
                         datos, conn, estado_id=estado.get("id"))
    except Exception as exc:
        _log(f"no se pudo guardar el paso {paso}: {exc}")


def _cargar_cm(estado, usuario, datos, folio, conn):
    """Carga la cotización y sigue con las partidas (o cierra con el motivo)."""
    try:
        cm = _cm(folio, conn)
    except Exception as exc:
        _log(f"no se pudo leer la cotización CM{folio}: {exc}")
        return _cerrar(estado, PASO_ERROR, "sin cotización",
                       TEXTO_NO_GUARDE.format(
                           motivo="no se pudo leer la cotización."),
                       datos, conn)
    if not cm:
        datos["espera"] = "folio"
        _guardar_estado(estado, usuario, PASO_CAPTURA, datos, conn)
        return TEXTO_CM_NO_EXISTE.format(folio=f"CM{folio:05d}")
    color = cm.get("Color")
    try:
        color = int(color or 0)
    except (TypeError, ValueError):
        color = 0
    if color in COLORES_BLOQUEADOS:
        return _cerrar(estado, PASO_ERROR, "cotización bloqueada",
                       TEXTO_CM_BLOQUEADA.format(folio=f"CM{folio:05d}"),
                       datos, conn)
    datos["folio_cm"] = int(folio)
    datos["cm"] = {clave: cm.get(clave) for clave in
                   ("IdCliente", "Contacto", "Descripcion", "Autor")}
    datos["espera"] = "partidas"
    _guardar_estado(estado, usuario, PASO_CAPTURA, datos, conn)
    if datos.get("partidas"):
        return _avanzar(estado, usuario, datos, conn)
    return TEXTO_PARTIDAS


def _avanzar(estado, usuario, datos, conn):
    """Siguiente pregunta o el resumen, según lo que falte."""
    if not datos.get("folio_cm"):
        datos["espera"] = "folio"
        _guardar_estado(estado, usuario, PASO_CAPTURA, datos, conn)
        return TEXTO_FOLIO
    if not datos.get("partidas"):
        datos["espera"] = "partidas"
        _guardar_estado(estado, usuario, PASO_CAPTURA, datos, conn)
        return TEXTO_PARTIDAS
    datos["espera"] = None
    _guardar_estado(estado, usuario, PASO_CONFIRMAR, datos, conn)
    return _resumen(datos)


def _iniciar(datos_mensaje, usuario, texto, conn):
    """Arranca el alta con lo que ya venga dicho en el mensaje."""
    estado = {"id": None, "paso": "", "datos": {},
              "chat_id": datos_mensaje.get("chat_id"),
              "id_usuario": _id_usuario(usuario)}
    datos = {"folio_cm": None, "cm": None, "partidas": None,
             "cliente": None, "contacto": None, "descripcion": None,
             "espera": None}
    datos.update(_etiquetas(texto))
    partidas = _partidas_de_texto(texto)
    if partidas:
        datos["partidas"] = partidas
    folio = _folio_cm(texto)
    if folio is None:
        return _avanzar(estado, usuario, datos, conn)
    return _cargar_cm(estado, usuario, datos, folio, conn)


def _continuar(estado, usuario, texto, norm, conn):
    """Sigue el flujo con lo que acaba de escribir la persona."""
    datos = dict(estado.get("datos") or {})
    paso = estado.get("paso")
    espera = datos.get("espera")

    if paso == PASO_CONFIRMAR:
        corregido = _etiquetas(texto)
        if corregido:
            datos.update(corregido)
            _guardar_estado(estado, usuario, PASO_CONFIRMAR, datos, conn)
            return _resumen(datos)
        if _afirmativo(norm):
            return _ejecutar(estado, usuario, datos, conn)
        return _resumen(datos)

    if espera == "folio":
        folio = _folio_cm(texto)
        if folio is None:
            return TEXTO_FOLIO_INVALIDO
        return _cargar_cm(estado, usuario, datos, folio, conn)

    if espera == "partidas":
        partidas = _partidas_de_texto(texto, permitir_sin_cantidad=True)
        if not partidas:
            return TEXTO_PARTIDAS_INVALIDAS
        datos["partidas"] = partidas
        datos.update(_etiquetas(texto))

    return _avanzar(estado, usuario, datos, conn)


def _ejecutar(estado, usuario, datos, conn):
    """Confirma y guarda. Solo se llega aquí con un «sí»."""
    partidas = datos.get("partidas") or []
    if not partidas:
        return _cerrar(estado, PASO_ERROR, "sin partidas",
                       TEXTO_PARTIDAS_VACIAS, datos, conn)
    cm = datos.get("cm") or {}
    encabezado = {
        "IdCliente": datos.get("cliente") or cm.get("IdCliente") or "",
        "Contacto": datos.get("contacto") or cm.get("Contacto") or "",
        "Descripcion": datos.get("descripcion") or cm.get("Descripcion") or "",
        "Autor": cm.get("Autor") or "",
    }
    creado_por = str((usuario or {}).get("nombre") or "").strip()
    folio_cm = int(datos.get("folio_cm") or 0)

    # Se vuelve a leer la CM antes de escribir: entre el resumen y el «sí»
    # pudo bloquearse, y Admon tampoco permite remisiones de una bloqueada.
    try:
        actual = _cm(folio_cm, conn)
    except Exception as exc:
        _log(f"no se pudo revalidar la cotización CM{folio_cm}: {exc}")
        actual = None
    if actual:
        try:
            color = int(actual.get("Color") or 0)
        except (TypeError, ValueError):
            color = 0
        if color in COLORES_BLOQUEADOS:
            return _cerrar(estado, PASO_ERROR, "cotización bloqueada",
                           TEXTO_CM_BLOQUEADA.format(folio=f"CM{folio_cm:05d}"),
                           datos, conn)

    try:
        nuevo, folio_rm = _insertar(folio_cm, encabezado, partidas,
                                    creado_por, conn)
    except Exception as exc:
        _log(f"no se pudo insertar la remisión: {exc}")
        return _cerrar(estado, PASO_ERROR, "error al guardar",
                       TEXTO_NO_GUARDE.format(
                           motivo="hubo un error al guardar."), datos, conn)

    datos["id_remision"] = nuevo
    datos["folio"] = folio_rm
    texto = (f"Remisión {folio_rm} creada con {len(partidas)} "
             f"partida{'s' if len(partidas) != 1 else ''}. "
             f"Admon: {ADMON_URL}/cotizaciones/{folio_cm} "
             f"Field: {FIELD_URL}/remisiones")
    return _cerrar(estado, PASO_HECHO, f"remisión {folio_rm}", texto,
                   datos, conn)


# ─── Consultas públicas de la acción ─────────────────────────────────────────
def en_curso(chat_id, conn=None):
    """True si el chat tiene una remisión a medias."""
    if conn is None:
        try:
            import config_db
            if not str((config_db.load_db_config() or {}).get(
                    "password") or "").strip():
                return False
        except Exception:
            return False
    try:
        return bool(_leer_estado(chat_id, conn))
    except Exception:
        return False


def cancelar(chat_id, conn=None):
    """
    Cierra la acción en curso sin escribir en Admon.

    Se usa cuando la persona pide otra consulta en medio del flujo. Devuelve
    True si había una acción que cerrar.
    """
    try:
        estado = _leer_estado(chat_id, conn)
    except Exception as exc:
        _log(f"no se pudo leer la acción para cancelarla: {exc}")
        return False
    if not estado:
        return False
    _cerrar(estado, PASO_CANCELADO, "interrumpido por otra consulta",
            "", estado.get("datos") or {}, conn)
    return True


# ─── Entrada ─────────────────────────────────────────────────────────────────
def atender(datos, persona=None, conn=None):
    """
    Devuelve la respuesta de la remisión, o None si no hay nada que atender.

    `persona` es la fila de `HUB_UsuariosWhatsapp`/`HUB_Users` ya resuelta.
    Si se omite, se resuelve por el teléfono. Un desconocido devuelve None
    siempre: solo se consulta y se escribe a nombre de alguien registrado.
    """
    datos = datos or {}
    chat_id = str(datos.get("chat_id") or "").strip()
    if not chat_id:
        return None

    usuario = persona if persona is not None else _resolver_persona(
        datos.get("telefono"))
    if not _id_usuario(usuario):
        return None

    if str(chat_id).endswith("@g.us"):
        return None

    if not _whatsapp_activo():
        return None

    texto = _texto(datos.get("texto"))
    norm = _normalizar(texto)

    try:
        estado = _leer_estado(chat_id, conn)

        if estado and _es_cancelar(norm):
            return _cerrar(estado, PASO_CANCELADO, "cancelado por la persona",
                           TEXTO_CANCELADO, estado.get("datos") or {}, conn)

        if estado:
            return _continuar(estado, usuario, texto, norm, conn)

        que = intencion(texto)
        if que == "consulta":
            return _consultar(texto, conn) or TEXTO_SIN_INTENCION
        if que == "firma":
            rm = _folio_rm(texto)
            folio = f"RM-CM{rm[0]:05d}-{rm[1]:02d}" if rm else "esa remisión"
            return TEXTO_FIRMA.format(field=FIELD_URL, folio=folio)
        if que == "alta":
            return _iniciar({"chat_id": chat_id}, usuario, texto, conn)
    except Exception as exc:
        _log(f"la remisión falló y se ignora: {exc}")
        return None

    return None
