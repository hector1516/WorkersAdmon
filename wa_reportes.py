"""
wa_reportes.py — reportes de servicio por WhatsApp
==================================================

Lo que la persona hace por WhatsApp tiene que quedar **igual** que si lo
hubiera hecho en Field: mismas tablas, mismas validaciones, mismos campos y el
mismo estado inicial. La referencia es:

    field/api/routers/reportes.py          (crear, firma remota, fotos, PDF)
    field/src/routes/reportes/             (formulario y estados de la app)
    eccsa_db.get_service_report_by_id      (lectura del reporte)
    pdf_generator.generate_service_report_pdf

Flujos (una fila de `HUB_BotAcciones` con `Accion = 'reporte_servicio'` guarda
en qué paso va el chat):

    crear:   cliente -> máquina/línea -> descripción -> técnicos
             -> resumen + «sí» -> se guarda (Estatus 'Borrador')

    cerrar:  se valida que el reporte sea de quien escribe; si falta la
             descripción se pide; resumen + «sí» -> Estatus 'Completado'

    firma:   «liga de firma RS-00042» devuelve el enlace de firma remota del
             cliente (mismo token de 24 h y mismo texto que genera Field).

    pdf:     «pdf del reporte RS-00042» devuelve el enlace del PDF y lo deja
             listo en `pdf_de()` para que el webhook lo mande como documento.

- Solo usuarios registrados. En grupos no se atiende.
- «no» / «cancelar» cierra el flujo y no escribe nada.
- Sin «sí» no se escribe en Field.
- Las fotos que llegan durante el flujo se guardan en `ReportesServicioFotos`
  al confirmar, con la misma compresión y el mismo `Orden` que Field.
- Todo fallo se registra y devuelve un mensaje claro; nunca lanza.

Contrato:

    atender(datos, persona=None, conn=None, adjunto=None) -> str | None
    recordar_sin_firmar(conn=None) -> list[dict]     (para un worker futuro)
    pdf_de(id_reporte, conn=None) -> (bytes | None, folio | None)

`datos` es lo que arma `panel/wa_webhook._extraer` (`chat_id`, `telefono`,
`texto`, `tipo`); `adjunto` es lo que devuelve `wa_adjuntos.recibir`.

    python -m py_compile wa_reportes.py
    python -m unittest tests.test_wa_reportes -v
"""
import io
import json
import os
import re
import unicodedata
import uuid

from tz_mx import now_mx

ACCION = "reporte_servicio"

PASO_CLIENTE = "cliente"
PASO_MAQUINA = "maquina"
PASO_DESCRIPCION = "descripcion"
PASO_TECNICOS = "tecnicos"
PASO_CONFIRMAR = "confirmar"
PASO_HECHO = "hecho"
PASO_CANCELADO = "cancelado"
PASO_ERROR = "error"

MODO_CREAR = "crear"
MODO_CERRAR = "cerrar"

# Un paso final deja la fila como bitácora y el chat sin acción en curso.
FINALES = frozenset({PASO_HECHO, PASO_CANCELADO, PASO_ERROR})

# Una conversación a medias de hace más de esto ya no es la misma intención.
VIGENCIA_HORAS = 2

# Mismo estado inicial y mismo estado de cierre que muestra Field.
ESTATUS_BORRADOR = "Borrador"
ESTATUS_COMPLETADO = "Completado"
ESTATUS_FIRMADO = "Firmado"

# Base pública de Field: los enlaces que se reenvían al cliente salen de aquí.
FIELD_URL = (os.environ.get("FIELD_PUBLIC_URL") or
             "https://field.ecc-sa.com.mx").rstrip("/")

MAX_TEXTO = 1000
MAX_CLIENTE = 200
MAX_MAQUINA = 150
MAX_DESCRIPCION = 1000
MAX_TECNICOS = 5
MAX_TECNICO = 100

AFIRMATIVOS = frozenset({
    "si", "sí", "confirmo", "confirmar", "correcto", "va", "ok", "okay",
    "dale", "adelante", "guardalo", "guárdalo", "guardar", "crealo",
    "créalo", "cerrar", "cierra",
})
NEGATIVOS = frozenset({
    "no", "cancelar", "cancela", "cancelalo", "nel", "mejor no",
    "no gracias", "no, gracias",
})

# Verbos de alta: «nuevo reporte» sí es una acción; «mis reportes» es una
# consulta y la sigue contestando el bot de reglas.
VERBOS_ALTA = ("nuevo", "nueva", "crear", "crea", "creo", "levantar",
               "levanta", "registrar", "registra", "capturar", "captura",
               "alta", "abrir", "abre")
VERBOS_CIERRE = ("cerrar", "cierra", "concluir", "concluye", "terminar",
                 "termina")
PALABRAS_FIRMA = ("firma", "firmar", "liga", "enlace", "link")

RE_FOLIO = re.compile(r"\bRS\s*-?\s*(\d{1,6})\b", re.IGNORECASE)
RE_NUMERO = re.compile(r"\b(\d{1,6})\b")
RE_CLIENTE = re.compile(r"para\s+([^\n,;]{2,200})", re.IGNORECASE)
RE_MAQUINA = re.compile(
    r"(?:m[aá]quina|l[ií]nea|equipo)\s*[:=]\s*([^\n,;]{2,150})",
    re.IGNORECASE)
RE_DESCRIPCION = re.compile(
    r"(?:servicio|descripci[oó]n|trabajo)\s*[:=]\s*([^\n]{5,1000})",
    re.IGNORECASE)
RE_TECNICOS = re.compile(r"t[eé]cnicos?\s*[:=]\s*([^\n]{2,300})",
                         re.IGNORECASE)

# ─── Textos (sin emojis) ─────────────────────────────────────────────────────
TEXTO_CLIENTE = ("Con gusto te levanto el reporte de servicio. "
                 "¿Para qué cliente es? Escríbelo como aparece en Field.")
TEXTO_CLIENTE_CORTO = ("El nombre del cliente es muy corto. "
                       "Escríbelo completo, como aparece en Field.")
TEXTO_MAQUINA = ("¿En qué máquina o línea se hizo el servicio? "
                 "Escríbela como viene en el equipo.")
TEXTO_DESCRIPCION = ("¿Qué servicio se realizó? Describe el trabajo "
                     "con el detalle que quieras que salga en el reporte.")
TEXTO_DESCRIPCION_CORTA = ("La descripción quedó muy corta. "
                           "Escríbeme qué servicio se realizó.")
TEXTO_TECNICOS = ("¿Quién más participó? Escribe los nombres separados por "
                  "coma. Si fuiste solo tú, responde «ninguno».")
TEXTO_CANCELADO = "Cancelé el reporte. No se guardó nada."
TEXTO_FALLO = ("No pude completar la operación del reporte. "
               "No se guardó nada; intenta de nuevo en un momento.")
TEXTO_NO_IMAGEN = ("Para las fotos del reporte necesito una imagen "
                   "(JPG o PNG). Ese archivo no lo puedo usar.")
TEXTO_FOTO_GRANDE = ("La foto pasa de 10 MB y no la puedo bajar. "
                     "Mándala otra vez más chica o compártela como foto.")
TEXTO_SIN_FOLIO = ("Dime el folio del reporte, por ejemplo: "
                   "«cerrar reporte RS-00042».")
TEXTO_NO_EXISTE = "No encontré el reporte {ref} en Field."
TEXTO_SIN_ACCESO = ("El reporte {folio} no es tuyo en Field, así que no "
                    "puedo hacer esa operación.")
TEXTO_YA_FIRMADO = ("El reporte {folio} ya está firmado por el cliente; "
                    "no se puede volver a cerrar.")
TEXTO_YA_CERRADO = "El reporte {folio} ya está marcado como Completado."
TEXTO_NO_GUARDE = "No pude guardar el reporte: {motivo} No se registró nada."
TEXTO_NO_CIERRE = "No pude cerrar el reporte: {motivo} No se cambió nada."
TEXTO_SIN_NOMBRE = ("No pude identificar tu nombre en Field, así que no "
                    "puedo levantar el reporte a tu nombre.")

# Mismo texto de Field (`_build_firma_mensaje`), para que el cliente reciba
# exactamente lo que la app manda.
TEXTO_FIRMA = (
    "Estimado(a) cliente {cliente}:\n\n"
    "Le compartimos el enlace para firmar de forma remota el reporte de "
    "servicio {folio}, atendido por el ingeniero {tecnico}.\n\n"
    "Instrucciones de firma:\n"
    "1. Abra el enlace que aparece al final de este mensaje (desde su "
    "telefono celular funciona perfecto).\n"
    "2. Revise la informacion del servicio y, si esta conforme, firme "
    "dentro del recuadro con su dedo o mouse.\n"
    "3. Presione <<Guardar firma>> y listo: su conformidad quedara "
    "registrada en nuestro sistema.\n\n"
    "Datos importantes:\n"
    "- El enlace es personal y de UN SOLO USO.\n"
    "- Tiene vigencia de 24 horas (despues de ese tiempo expira, como el "
    "pan de ayer).\n"
    "- Si algo no cuadra, avisenos y le generamos uno nuevo sin problema.\n\n"
    "Enlace de firma:\n{enlace}"
)


def _log(mensaje):
    print(f"[wa_reportes] {mensaje}", flush=True)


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


def _nombre(usuario):
    if not isinstance(usuario, dict):
        return ""
    return _texto(usuario.get("nombre") or usuario.get("Nombre"), MAX_TECNICO)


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


def _es_cancelar(norm):
    return norm in NEGATIVOS or norm.startswith("cancel")


def _afirmativo(norm):
    if not norm:
        return False
    if norm in AFIRMATIVOS:
        return True
    return norm.startswith("si ") or norm.startswith("confirmo")


def _referencia(texto):
    """Folio `RS-00042` del mensaje, o su número. Devuelve (tipo, valor)."""
    crudo = _texto(texto)
    m = RE_FOLIO.search(crudo)
    if m:
        return "folio", f"RS-{int(m.group(1)):05d}"
    m = RE_NUMERO.search(crudo)
    if m:
        return "id", int(m.group(1))
    return None, None


def _menciona_reporte(norm):
    return "reporte" in norm or re.search(r"\brs\b", norm) is not None


def _pide_cerrar(norm):
    return (_menciona_reporte(norm)
            and any(verbo in norm.split() for verbo in VERBOS_CIERRE))


def _pide_firma(norm):
    return (_menciona_reporte(norm)
            and any(palabra in norm for palabra in PALABRAS_FIRMA))


def _pide_pdf(norm):
    return "pdf" in norm and _menciona_reporte(norm)


def _pide_crear(norm):
    if "reporte" not in norm:
        return False
    if "sin firmar" in norm or "recordatorio" in norm:
        return False
    return any(verbo in norm.split() for verbo in VERBOS_ALTA)


def pide(texto):
    """True si el mensaje pide una acción de reportes (lo usa el webhook)."""
    norm = _normalizar(texto)
    return (_pide_cerrar(norm) or _pide_firma(norm) or _pide_pdf(norm)
            or _pide_crear(norm))


def _imagen(adjunto):
    """True si el adjunto se puede usar como foto del reporte."""
    if not isinstance(adjunto, dict) or adjunto.get("error"):
        return False
    return str(adjunto.get("mime") or "").lower().startswith("image/")


def _adjunto_limpio(adjunto):
    """Solo lo que se guarda en el JSON del estado (nunca los bytes)."""
    return {
        "id": adjunto.get("id"),
        "ruta": _texto(adjunto.get("ruta"), 400),
        "mime": _texto(adjunto.get("mime"), 100),
        "nombre": _texto(adjunto.get("nombre"), 200),
        "bytes": adjunto.get("bytes") or 0,
    }


def _leer_datos(texto):
    """Saca cliente, máquina, descripción y técnicos del mensaje inicial."""
    crudo = _texto(texto)
    datos = {}
    if not crudo:
        return datos
    m = RE_CLIENTE.search(crudo)
    if m:
        datos["cliente"] = _texto(m.group(1), MAX_CLIENTE).strip(" .,;-")
    m = RE_MAQUINA.search(crudo)
    if m:
        datos["maquina"] = _texto(m.group(1), MAX_MAQUINA).strip(" .,;-")
    m = RE_DESCRIPCION.search(crudo)
    if m:
        datos["descripcion"] = _texto(m.group(1), MAX_DESCRIPCION)
    m = RE_TECNICOS.search(crudo)
    if m:
        datos["tecnicos"] = _tecnicos(m.group(1))
    return {k: v for k, v in datos.items() if v not in ("", None, [])}


def _tecnicos(texto):
    """Lista de nombres adicionales. «ninguno» y variantes son lista vacía."""
    norm = _normalizar(texto)
    if not norm or norm in ("ninguno", "ninguna", "no", "solo yo", "yo"):
        return []
    partes = re.split(r"[,;/]|\s+y\s+", str(texto or ""), flags=re.IGNORECASE)
    nombres = []
    for parte in partes:
        nombre = _texto(parte, MAX_TECNICO).strip(" .,;-")
        if nombre and _normalizar(nombre) not in ("ninguno", "ninguna"):
            nombres.append(nombre)
    return nombres[:MAX_TECNICOS]


# ─── Estado de la conversación ───────────────────────────────────────────────
def _conexion():
    """Conexión compartida del hilo (NO cerrar). Los tests la doblan."""
    import eccsa_db
    return eccsa_db.get_connection()


def _leer_estado(chat_id, conn=None):
    """
    Fila más reciente del chat, si sigue viva. Devuelve
    `{"id", "paso", "datos", "chat_id", "id_usuario"}` o None.
    """
    conexion = conn if conn is not None else _conexion()
    with conexion.cursor(as_dict=True) as cur:
        # Se filtra por `Accion`: la tabla es compartida con las otras
        # acciones del bot y sin el filtro se leería el estado de otra.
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
    """Deja la fila en un paso final con el resultado y devuelve el texto."""
    datos = dict(datos or {})
    datos["resultado"] = resultado
    datos["cerrado"] = now_mx().strftime("%Y-%m-%d %H:%M")
    try:
        _escribir_estado(estado.get("chat_id"), estado.get("id_usuario"),
                         paso, datos, conn, estado_id=estado.get("id"))
    except Exception as exc:
        _log(f"no se pudo cerrar la acción: {exc}")
    return texto


# ─── Consultas de apoyo (mismo camino que Field) ─────────────────────────────
def _reporte_por_folio(folio, conn=None):
    """Reporte por folio, con las columnas que usa Field."""
    try:
        conexion = conn if conn is not None else _conexion()
        with conexion.cursor(as_dict=True) as cur:
            cur.execute(
                "SELECT IdReporte, Folio, Cliente, Tecnico, "
                "DescripcionServicio, MaquinaLinea, Estatus, Fecha, "
                "FirmaConformidad FROM ReportesServicio WHERE Folio = %s",
                (folio,))
            return cur.fetchone()
    except Exception as exc:
        _log(f"no se pudo leer el reporte {folio}: {exc}")
        return None


def _reporte_por_id(id_reporte, conn=None):
    """Reporte por IdReporte (solo para resolver un número suelto)."""
    try:
        conexion = conn if conn is not None else _conexion()
        with conexion.cursor(as_dict=True) as cur:
            cur.execute(
                "SELECT IdReporte, Folio, Cliente, Tecnico, "
                "DescripcionServicio, MaquinaLinea, Estatus, Fecha, "
                "FirmaConformidad FROM ReportesServicio "
                "WHERE IdReporte = %s", (int(id_reporte),))
            return cur.fetchone()
    except Exception as exc:
        _log(f"no se pudo leer el reporte #{id_reporte}: {exc}")
        return None


def _resolver_reporte(texto, conn=None):
    """El reporte al que se refiere el mensaje, o None."""
    tipo, valor = _referencia(texto)
    if tipo == "folio":
        return _reporte_por_folio(valor, conn)
    if tipo == "id":
        # Un número suelto se prueba primero como folio (RS-00042), que es
        # como lo escribe la gente; si no existe, como IdReporte.
        reporte = _reporte_por_folio(f"RS-{valor:05d}", conn)
        if reporte:
            return reporte
        return _reporte_por_id(valor, conn)
    return None


def _tiene_acceso(id_reporte, nombre, conn=None):
    """
    True si el reporte es del técnico (principal o adicional).

    Es la misma condición de `GET /reportes/{id}` de Field.
    """
    if not id_reporte or not nombre:
        return False
    try:
        conexion = conn if conn is not None else _conexion()
        with conexion.cursor(as_dict=True) as cur:
            cur.execute(
                "SELECT TOP 1 1 AS ok FROM ReportesServicio r "
                "WHERE r.IdReporte = %s AND (r.Tecnico = %s OR r.IdReporte IN ("
                "  SELECT rt.IdReporte FROM ReportesServicioTecnicos rt"
                "  INNER JOIN HUB_Users u ON rt.IdUsuario = u.Id"
                "  WHERE u.Nombre = %s))",
                (int(id_reporte), nombre, nombre))
            return bool(cur.fetchone())
    except Exception as exc:
        _log(f"no se pudo validar el acceso al reporte {id_reporte}: {exc}")
        return False


def _folio(reporte):
    return _texto((reporte or {}).get("Folio"), 20)


def _id_reporte(reporte):
    try:
        return int((reporte or {}).get("IdReporte"))
    except (TypeError, ValueError):
        return None


def _falta_descripcion(reporte):
    return not _texto((reporte or {}).get("DescripcionServicio"))


# ─── Escrituras (mismo SQL que Field) ────────────────────────────────────────
def _guardar_tecnicos(cur, id_reporte, nombres):
    """
    Guarda los técnicos adicionales con el mismo INSERT de Field
    (`_save_tecnicos` de `field/api/routers/reportes.py`).
    """
    cur.execute("DELETE FROM ReportesServicioTecnicos WHERE IdReporte = %s",
                (id_reporte,))
    for nombre in nombres or []:
        nombre = _texto(nombre, MAX_TECNICO).strip()
        if not nombre:
            continue
        cur.execute(
            "SELECT Id FROM HUB_Users WHERE LTRIM(RTRIM(Nombre)) = %s",
            (nombre,))
        fila = cur.fetchone()
        if not fila:
            # Misma búsqueda parcial que Field, solo para usuarios activos.
            cur.execute(
                "SELECT Id FROM HUB_Users WHERE LTRIM(RTRIM(Nombre)) LIKE %s "
                "AND Activo = 1", (f"%{nombre}%",))
            fila = cur.fetchone()
        if fila:
            cur.execute(
                "INSERT INTO ReportesServicioTecnicos (IdReporte, IdUsuario) "
                "VALUES (%s, %s)", (id_reporte, fila[0]))


def _crear_reporte(datos, usuario, conn=None):
    """
    Inserta el reporte igual que `POST /reportes` de Field.

    Estado inicial 'Borrador', folio con el IdReporte real y técnicos
    adicionales en `ReportesServicioTecnicos`. `IdLocal` es el mismo
    mecanismo de idempotencia de la app; aquí se genera uno por chat.
    Devuelve (ok, {"id", "folio"} | motivo).
    """
    conexion = conn if conn is not None else _conexion()
    id_local = f"wa-{uuid.uuid4().hex[:32]}"
    cur = None
    try:
        cur = conexion.cursor()
        cur.execute(
            "SELECT IdReporte, Folio FROM ReportesServicio WHERE IdLocal = %s",
            (id_local,))
        ya = cur.fetchone()
        if ya:
            return True, {"id": int(ya[0]), "folio": ya[1]}

        cur.execute("SELECT ISNULL(MAX(IdReporte), 0) + 1 FROM ReportesServicio")
        fila = cur.fetchone()
        tmp_folio = f"RS-{int(fila[0] if fila else 1):05d}"
        cur.execute(
            """
            INSERT INTO ReportesServicio
            (Folio, Cliente, Contacto, CorreoContacto, Fecha, Tecnico,
             DescripcionServicio, Notas, MaquinaLinea, FechaHoraInicio,
             FechaHoraFin, TiempoTraslado, TiempoComida, Estatus, IdLocal)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    'Borrador', %s);
            SELECT SCOPE_IDENTITY();
            """,
            (tmp_folio, datos.get("cliente"), None, None,
             now_mx().strftime("%Y-%m-%d"), _nombre(usuario),
             datos.get("descripcion"), None, datos.get("maquina"),
             None, None, 0, 0, id_local))
        nueva = cur.fetchone()
        id_reporte = int(nueva[0]) if nueva and nueva[0] else None
        if not id_reporte:
            conexion.rollback()
            return False, "no se obtuvo el número del reporte."
        folio = f"RS-{id_reporte:05d}"
        if folio != tmp_folio:
            cur.execute(
                "UPDATE ReportesServicio SET Folio = %s WHERE IdReporte = %s",
                (folio, id_reporte))
        _guardar_tecnicos(cur, id_reporte, datos.get("tecnicos"))
        conexion.commit()
        return True, {"id": id_reporte, "folio": folio}
    except Exception as exc:
        _log(f"no se pudo crear el reporte: {exc}")
        try:
            conexion.rollback()
        except Exception:
            pass
        return False, "hubo un error al guardar."
    finally:
        if cur is not None:
            try:
                cur.close()
            except Exception:
                pass


def _leer_archivo(ruta):
    """Bytes del adjunto guardado; None si el archivo ya no está."""
    ruta = str(ruta or "").strip()
    if not ruta or not os.path.isfile(ruta):
        return None
    try:
        with open(ruta, "rb") as archivo:
            return archivo.read()
    except Exception as exc:
        _log(f"no se pudo leer {ruta}: {exc}")
        return None


def _comprimir_foto(data, max_dim=960, quality=45):
    """
    Misma compresión que `_compress_photo` de Field, antes de guardar en
    `ReportesServicioFotos`. Si Pillow falla, se guarda el original.
    """
    if not data:
        return data
    try:
        from PIL import Image, ImageOps
        img = Image.open(io.BytesIO(data))
        img = ImageOps.exif_transpose(img)
        if img.mode in ("RGBA", "P", "LA"):
            fondo = Image.new("RGB", img.size, (255, 255, 255))
            fondo.paste(img, mask=img.split()[-1] if img.mode == "RGBA" else None)
            img = fondo
        elif img.mode != "RGB":
            img = img.convert("RGB")
        img.thumbnail((max_dim, max_dim), Image.LANCZOS)
        salida = io.BytesIO()
        img.save(salida, format="JPEG", quality=quality, optimize=True,
                 progressive=True)
        comprimida = salida.getvalue()
        if len(comprimida) < len(data) or len(data) > 400_000:
            return comprimida
        return data
    except Exception:
        return data


def _guardar_fotos(id_reporte, fotos, conn=None):
    """
    Adjunta las fotos del chat al reporte, con la misma tabla, compresión y
    `Orden` que `POST /reportes/{id}/fotos` de Field. Devuelve cuántas quedaron.
    """
    if not id_reporte or not fotos:
        return 0
    conexion = conn if conn is not None else _conexion()
    guardadas = 0
    cur = None
    try:
        cur = conexion.cursor()
        for foto in fotos:
            data = _leer_archivo((foto or {}).get("ruta"))
            if not data:
                continue
            data = _comprimir_foto(data)
            cur.execute(
                """
                DECLARE @orden INT;
                SELECT @orden = ISNULL(MAX(Orden), 0) + 1
                FROM ReportesServicioFotos WITH (UPDLOCK) WHERE IdReporte = %s;
                IF @orden IS NULL SET @orden = 1;
                INSERT INTO ReportesServicioFotos
                (IdReporte, FotoComprimida, Orden)
                VALUES (%s, %s, @orden);
                """, (int(id_reporte), int(id_reporte), data))
            guardadas += 1
        conexion.commit()
    except Exception as exc:
        _log(f"no se pudieron adjuntar las fotos del reporte {id_reporte}: {exc}")
        try:
            conexion.rollback()
        except Exception:
            pass
        return 0
    finally:
        if cur is not None:
            try:
                cur.close()
            except Exception:
                pass
    return guardadas


def _cerrar_reporte(id_reporte, conn=None):
    """Marca el reporte como 'Completado', el estado de cierre de Field."""
    conexion = conn if conn is not None else _conexion()
    cur = None
    try:
        cur = conexion.cursor()
        cur.execute(
            "UPDATE ReportesServicio SET Estatus = %s WHERE IdReporte = %s",
            (ESTATUS_COMPLETADO, int(id_reporte)))
        afectadas = getattr(cur, "rowcount", 1)
        conexion.commit()
        return afectadas != 0
    except Exception as exc:
        _log(f"no se pudo cerrar el reporte {id_reporte}: {exc}")
        try:
            conexion.rollback()
        except Exception:
            pass
        return False
    finally:
        if cur is not None:
            try:
                cur.close()
            except Exception:
                pass


# ─── Firma remota y PDF (mismos tokens y mismo generador que Field) ──────────
def _firma_reporte(id_reporte, conn=None):
    """
    Enlace de firma remota para el cliente, reusando el token vigente.

    Es el mismo flujo de `POST /reportes/{id}/firma-remota`: un token de 64
    caracteres, 24 horas y un solo uso en `HUB_SignatureTokens`; el enlace que
    abre el cliente es `https://field.ecc-sa.com.mx/?firma=<token>`.
    Devuelve {"url", "token", "nuevo"} o None.
    """
    conexion = conn if conn is not None else _conexion()
    try:
        with conexion.cursor(as_dict=True) as cur:
            cur.execute(
                "SELECT Token FROM HUB_SignatureTokens "
                "WHERE IdReporte = %s AND UsedAt IS NULL "
                "AND ExpiresAt > GETDATE() ORDER BY ExpiresAt DESC",
                (int(id_reporte),))
            fila = cur.fetchone()
            if fila:
                token = fila["Token"]
                nuevo = False
            else:
                cur.execute(
                    "DELETE FROM HUB_SignatureTokens "
                    "WHERE IdReporte = %s AND UsedAt IS NULL",
                    (int(id_reporte),))
                token = uuid.uuid4().hex + uuid.uuid4().hex
                cur.execute(
                    "INSERT INTO HUB_SignatureTokens "
                    "(Token, IdReporte, CreatedAt, ExpiresAt) "
                    "VALUES (%s, %s, GETDATE(), DATEADD(HOUR, 24, GETDATE()))",
                    (token, int(id_reporte)))
                conexion.commit()
                nuevo = True
        return {"url": f"{FIELD_URL}/?firma={token}",
                "token": token, "nuevo": nuevo}
    except Exception as exc:
        _log(f"no se pudo generar la firma del reporte {id_reporte}: {exc}")
        return None


def _pdf_reporte(id_reporte, conn=None):
    """
    PDF del reporte con `pdf_generator.generate_service_report_pdf`, armando
    el dict igual que `GET /reportes/{id}/pdf` de Field.
    Devuelve (bytes | None, folio | None).
    """
    try:
        conexion = conn if conn is not None else _conexion()
        with conexion.cursor(as_dict=True) as cur:
            cur.execute(
                "SELECT r.*, c.Cliente AS ClienteNombre "
                "FROM ReportesServicio r "
                "LEFT JOIN clientes c ON r.Cliente = c.IdCliente "
                "WHERE r.IdReporte = %s", (int(id_reporte),))
            reporte = cur.fetchone()
            if not reporte:
                return None, None
            cur.execute(
                "SELECT u.Nombre FROM ReportesServicioTecnicos t "
                "INNER JOIN HUB_Users u ON t.IdUsuario = u.Id "
                "WHERE t.IdReporte = %s ORDER BY u.Nombre", (int(id_reporte),))
            reporte["TecnicosAdicionales"] = [
                r["Nombre"] for r in cur.fetchall() or []]
        from pdf_generator import generate_service_report_pdf
        pdf = generate_service_report_pdf(dict(reporte))
        return pdf, reporte.get("Folio")
    except Exception as exc:
        _log(f"no se pudo generar el PDF del reporte {id_reporte}: {exc}")
        return None, None


def pdf_de(id_reporte, conn=None):
    """PDF generado del reporte, para que el webhook lo mande. Nunca lanza."""
    try:
        return _pdf_reporte(id_reporte, conn)
    except Exception as exc:
        _log(f"pdf_de falló: {exc}")
        return None, None


def _marcar_usados(fotos, conn):
    """Marca los adjuntos como consumidos. Nunca estorba al reporte."""
    try:
        import wa_adjuntos
        for foto in fotos or []:
            if isinstance(foto, dict) and foto.get("id"):
                wa_adjuntos.marcar_usado(foto["id"], conn)
    except Exception as exc:
        _log(f"sin marcar los adjuntos: {exc}")


# ─── Pasos del flujo de creación ─────────────────────────────────────────────
def _siguiente_crear(datos):
    if not datos.get("cliente"):
        return PASO_CLIENTE
    if not datos.get("maquina"):
        return PASO_MAQUINA
    if not datos.get("descripcion"):
        return PASO_DESCRIPCION
    if datos.get("tecnicos") is None:
        return PASO_TECNICOS
    return PASO_CONFIRMAR


def _resumen_crear(datos, usuario):
    tecnicos = datos.get("tecnicos") or []
    fotos = datos.get("fotos") or []
    lineas = ["Voy a crear este reporte de servicio:", ""]
    lineas.append(f"Cliente: {datos.get('cliente') or '(falta)'}")
    lineas.append(f"Máquina o línea: {datos.get('maquina') or '(falta)'}")
    lineas.append(f"Servicio: {datos.get('descripcion') or '(falta)'}")
    lineas.append(f"Técnico: {_nombre(usuario) or '(falta)'}")
    lineas.append("Técnicos adicionales: " + (", ".join(tecnicos) if tecnicos
                                              else "ninguno"))
    lineas.append(f"Fotos: {len(fotos)}")
    lineas.append("")
    lineas.append("Responde «sí» para guardarlo o «no» para cancelar.")
    return "\n".join(lineas)


def _pregunta_crear(paso, datos, usuario):
    if paso == PASO_CLIENTE:
        return TEXTO_CLIENTE
    if paso == PASO_MAQUINA:
        return TEXTO_MAQUINA
    if paso == PASO_DESCRIPCION:
        return TEXTO_DESCRIPCION
    if paso == PASO_TECNICOS:
        return TEXTO_TECNICOS
    return _resumen_crear(datos, usuario)


def _avanzar_crear(estado, usuario, datos, conn):
    """Guarda el avance y devuelve la siguiente pregunta (o el resumen)."""
    paso = _siguiente_crear(datos)
    try:
        _escribir_estado(estado.get("chat_id"), _id_usuario(usuario), paso,
                         datos, conn, estado_id=estado.get("id"))
    except Exception as exc:
        _log(f"no se pudo guardar el paso {paso}: {exc}")
    return _pregunta_crear(paso, datos, usuario)


def _iniciar_crear(datos_mensaje, usuario, texto, conn, adjunto=None):
    """Arranca el alta con lo que venga escrito en el mensaje."""
    if not _nombre(usuario):
        return TEXTO_SIN_NOMBRE
    estado = {"id": None, "paso": "", "datos": {},
              "chat_id": datos_mensaje.get("chat_id"),
              "id_usuario": _id_usuario(usuario)}
    datos = _leer_datos(texto)
    datos.setdefault("fotos", [])
    if _imagen(adjunto):
        datos["fotos"].append(_adjunto_limpio(adjunto))
    return _avanzar_crear(estado, usuario, datos, conn)


def _ejecutar_crear(estado, usuario, datos, conn):
    """Confirma y guarda. Solo se llega aquí con un «sí»."""
    cliente = _texto(datos.get("cliente"), MAX_CLIENTE)
    if len(cliente) < 2:
        return _cerrar(estado, PASO_ERROR, "cliente inválido",
                       TEXTO_CLIENTE_CORTO, datos, conn)
    ok, info = _crear_reporte(datos, usuario, conn)
    if not ok:
        texto = TEXTO_NO_GUARDE.format(motivo=info)
        return _cerrar(estado, PASO_ERROR, str(info), texto, datos, conn)

    fotos = datos.get("fotos") or []
    guardadas = _guardar_fotos(info["id"], fotos, conn)
    _marcar_usados(fotos, conn)
    datos["reporte"] = {"id": info["id"], "folio": info["folio"]}
    texto = (f"Quedó creado el reporte {info['folio']} en estado "
             f"{ESTATUS_BORRADOR}, con {guardadas} foto(s) adjunta(s). "
             f"Ya aparece en Field: {FIELD_URL}/reportes/{info['id']}\n\n"
             f"Cuando el cliente esté presente, pide «liga de firma "
             f"{info['folio']}» y te devuelvo el enlace para reenviar.")
    return _cerrar(estado, PASO_HECHO, f"reporte {info['folio']} creado",
                   texto, datos, conn)


def _continuar_crear(estado, usuario, texto, norm, adjunto, conn):
    """Sigue el alta con lo que acaba de escribir o mandar la persona."""
    datos = dict(estado.get("datos") or {})
    datos.setdefault("fotos", [])
    paso = estado.get("paso") or ""

    if adjunto is not None:
        if adjunto.get("error"):
            return TEXTO_FOTO_GRANDE
        if not _imagen(adjunto):
            return TEXTO_NO_IMAGEN
        datos["fotos"].append(_adjunto_limpio(adjunto))
        if paso == PASO_CONFIRMAR:
            return _resumen_crear(datos, usuario)

    if paso == PASO_CONFIRMAR:
        if _afirmativo(norm):
            return _ejecutar_crear(estado, usuario, datos, conn)
        return _resumen_crear(datos, usuario)

    if texto:
        if paso == PASO_CLIENTE:
            valor = _texto(texto, MAX_CLIENTE).strip()
            if len(valor) < 2:
                return TEXTO_CLIENTE_CORTO
            datos["cliente"] = valor
        elif paso == PASO_MAQUINA:
            datos["maquina"] = _texto(texto, MAX_MAQUINA)
        elif paso == PASO_DESCRIPCION:
            valor = _texto(texto, MAX_DESCRIPCION)
            if len(valor) < 5:
                return TEXTO_DESCRIPCION_CORTA
            datos["descripcion"] = valor
        elif paso == PASO_TECNICOS:
            datos["tecnicos"] = _tecnicos(texto)

    return _avanzar_crear(estado, usuario, datos, conn)


# ─── Cierre ──────────────────────────────────────────────────────────────────
def _iniciar_cerrar(datos_mensaje, usuario, texto, conn):
    """Valida el reporte y pide la confirmación para marcarlo Completado."""
    reporte = _resolver_reporte(texto, conn)
    if not reporte:
        return TEXTO_NO_EXISTE.format(
            ref=(_referencia(texto)[1] or "indicado"))
    folio = _folio(reporte)
    nombre = _nombre(usuario)
    if not _tiene_acceso(_id_reporte(reporte), nombre, conn):
        return TEXTO_SIN_ACCESO.format(folio=folio)
    estatus = str(reporte.get("Estatus") or "").strip()
    if estatus == ESTATUS_FIRMADO:
        return TEXTO_YA_FIRMADO.format(folio=folio)
    if estatus == ESTATUS_COMPLETADO:
        return TEXTO_YA_CERRADO.format(folio=folio)

    estado = {"id": None, "paso": "", "datos": {},
              "chat_id": datos_mensaje.get("chat_id"),
              "id_usuario": _id_usuario(usuario)}
    datos = {"modo": MODO_CERRAR,
             "reporte": {"id": _id_reporte(reporte), "folio": folio,
                         "cliente": reporte.get("Cliente")}}
    if _falta_descripcion(reporte):
        datos["espera"] = "descripcion"
        try:
            _escribir_estado(estado.get("chat_id"), _id_usuario(usuario),
                             PASO_DESCRIPCION, datos, conn)
        except Exception as exc:
            _log(f"no se pudo guardar el cierre: {exc}")
        return (f"El reporte {folio} no tiene descripción del servicio. "
                "¿Qué servicio se realizó? La guardo antes de cerrarlo.")
    return _resumen_cerrar(estado, usuario, datos, reporte, conn)


def _resumen_cerrar(estado, usuario, datos, reporte, conn):
    """Muestra el resumen de cierre y espera el «sí»."""
    datos = dict(datos)
    datos["espera"] = "confirmar"
    try:
        nuevo = _escribir_estado(estado.get("chat_id"), _id_usuario(usuario),
                                 PASO_CONFIRMAR, datos, conn,
                                 estado_id=estado.get("id"))
        estado["id"] = nuevo or estado.get("id")
    except Exception as exc:
        _log(f"no se pudo pedir la confirmación del cierre: {exc}")
    lineas = [f"Voy a cerrar el reporte {datos['reporte']['folio']}:", ""]
    if datos.get("descripcion"):
        lineas.append(f"Servicio: {datos['descripcion']}")
    lineas.append(f"Cliente: {datos['reporte'].get('cliente') or 'N/A'}")
    linea_maquina = _texto((reporte or {}).get("MaquinaLinea"), MAX_MAQUINA)
    if linea_maquina:
        lineas.append(f"Máquina o línea: {linea_maquina}")
    lineas.append("")
    lineas.append("Quedará en estado Completado y te paso el PDF. "
                  "Responde «sí» para cerrarlo o «no» para cancelar.")
    return "\n".join(lineas)


def _continuar_cerrar(estado, usuario, texto, norm, conn):
    """Completa la descripción si falta, o confirma el cierre."""
    datos = dict(estado.get("datos") or {})
    espera = datos.get("espera")
    if espera == "descripcion":
        valor = _texto(texto, MAX_DESCRIPCION)
        if len(valor) < 5:
            return TEXTO_DESCRIPCION_CORTA
        datos["descripcion"] = valor
        reporte = _reporte_por_folio(datos["reporte"]["folio"], conn) or {}
        return _resumen_cerrar(estado, usuario, datos, reporte, conn)

    if not _afirmativo(norm):
        return _cerrar(estado, PASO_CANCELADO,
                       "cancelado sin cerrar el reporte", TEXTO_CANCELADO,
                       datos, conn)

    id_reporte = datos["reporte"]["id"]
    folio = datos["reporte"]["folio"]
    if not _tiene_acceso(id_reporte, _nombre(usuario), conn):
        return _cerrar(estado, PASO_ERROR, "sin acceso",
                       TEXTO_SIN_ACCESO.format(folio=folio), datos, conn)
    if _guarda_descripcion(id_reporte, datos.get("descripcion"), conn) is False:
        return _cerrar(estado, PASO_ERROR, "sin guardar descripción",
                       TEXTO_NO_CIERRE.format(motivo="no se pudo guardar la "
                                              "descripción."), datos, conn)
    if not _cerrar_reporte(id_reporte, conn):
        return _cerrar(estado, PASO_ERROR, "sin cerrar",
                       TEXTO_NO_CIERRE.format(motivo="el reporte no cambió."),
                       datos, conn)
    texto_ok = (f"El reporte {folio} quedó en estado {ESTATUS_COMPLETADO}. "
                f"PDF: {FIELD_URL}/reportes/{id_reporte}/pdf")
    return _cerrar(estado, PASO_HECHO, f"reporte {folio} cerrado",
                   texto_ok, datos, conn)


def _guarda_descripcion(id_reporte, descripcion, conn=None):
    """
    Guarda la descripción que faltaba, con el mismo UPDATE de Field
    (`PUT /reportes/{id}`). `None` significa "no había nada que guardar".
    """
    valor = _texto(descripcion, MAX_DESCRIPCION)
    if not valor:
        return True
    conexion = conn if conn is not None else _conexion()
    cur = None
    try:
        cur = conexion.cursor()
        cur.execute(
            "UPDATE ReportesServicio SET DescripcionServicio = %s "
            "WHERE IdReporte = %s", (valor, int(id_reporte)))
        conexion.commit()
        return True
    except Exception as exc:
        _log(f"no se pudo guardar la descripción del reporte {id_reporte}: {exc}")
        try:
            conexion.rollback()
        except Exception:
            pass
        return False
    finally:
        if cur is not None:
            try:
                cur.close()
            except Exception:
                pass


# ─── Firma y PDF por chat ────────────────────────────────────────────────────
def _iniciar_firma(datos_mensaje, usuario, texto, conn):
    """Devuelve el enlace de firma remota listo para reenviar al cliente."""
    reporte = _resolver_reporte(texto, conn)
    if not reporte:
        return TEXTO_NO_EXISTE.format(
            ref=(_referencia(texto)[1] or "indicado"))
    folio = _folio(reporte)
    if not _tiene_acceso(_id_reporte(reporte), _nombre(usuario), conn):
        return TEXTO_SIN_ACCESO.format(folio=folio)
    if str(reporte.get("Estatus") or "").strip() == ESTATUS_FIRMADO:
        return TEXTO_YA_FIRMADO.format(folio=folio)
    firma = _firma_reporte(_id_reporte(reporte), conn)
    if not firma:
        return TEXTO_FALLO
    cuerpo = TEXTO_FIRMA.format(
        cliente=reporte.get("Cliente") or "estimado cliente",
        folio=folio,
        tecnico=_nombre(usuario),
        enlace=firma["url"])
    encabezado = (f"Enlace de firma para el reporte {folio}:\n"
                  f"{firma['url']}\n")
    if firma.get("nuevo"):
        nota = "\nEl enlace es nuevo y vence en 24 horas."
    else:
        nota = "\nReutilicé el enlace vigente (vence en las próximas 24 horas)."
    return encabezado + nota + "\n\nTexto listo para reenviar al cliente:\n\n" \
        + cuerpo


def _iniciar_pdf(datos_mensaje, usuario, texto, conn):
    """Devuelve el enlace del PDF (y deja el archivo listo en `pdf_de`)."""
    reporte = _resolver_reporte(texto, conn)
    if not reporte:
        return TEXTO_NO_EXISTE.format(
            ref=(_referencia(texto)[1] or "indicado"))
    folio = _folio(reporte)
    id_reporte = _id_reporte(reporte)
    if not _tiene_acceso(id_reporte, _nombre(usuario), conn):
        return TEXTO_SIN_ACCESO.format(folio=folio)
    pdf, _ = _pdf_reporte(id_reporte, conn)
    if not pdf:
        return (f"No pude generar el PDF del reporte {folio} en este "
                "momento. Puedes abrirlo en Field: "
                f"{FIELD_URL}/reportes/{id_reporte}/pdf")
    return (f"PDF del reporte {folio}:\n"
            f"{FIELD_URL}/reportes/{id_reporte}/pdf\n\n"
            "El archivo se generó correctamente y está listo para enviarse "
            "como documento.")


# ─── Recordatorios (para un worker futuro) ───────────────────────────────────
def recordar_sin_firmar(conn=None):
    """
    Reportes sin firma de conformidad, uno por fila.

    Devuelve [{"id_reporte", "folio", "cliente", "tecnico", "fecha",
    "dias_sin_firma", "enlace", "enlace_firma"}]. No envía nada: el envío se
    integra después (WhatsApp o push). `enlace_firma` es la página de Field
    donde el técnico genera el enlace de firma remota; no se crean tokens
    desde un barrido de solo lectura.
    """
    try:
        conexion = conn if conn is not None else _conexion()
        with conexion.cursor(as_dict=True) as cur:
            # Misma condición de "sin firmar" que Field (`DATALENGTH` en vez
            # de LTRIM(RTRIM()) sobre el LOB de la firma).
            cur.execute(
                """
                SELECT TOP 500 r.IdReporte, r.Folio, r.Cliente, r.Tecnico,
                       r.Fecha,
                       DATEDIFF(DAY, r.Fecha, GETDATE()) AS DiasSinFirma
                FROM ReportesServicio r
                WHERE (r.FirmaConformidad IS NULL
                       OR DATALENGTH(r.FirmaConformidad) = 0)
                ORDER BY r.Fecha ASC, r.IdReporte ASC
                """)
            filas = cur.fetchall() or []
    except Exception as exc:
        _log(f"no se pudieron leer los reportes sin firmar: {exc}")
        return []

    salida = []
    for fila in filas:
        try:
            id_reporte = int(fila.get("IdReporte"))
        except (TypeError, ValueError, AttributeError):
            continue
        try:
            dias = int(fila.get("DiasSinFirma") or 0)
        except (TypeError, ValueError):
            dias = 0
        fecha = fila.get("Fecha")
        salida.append({
            "id_reporte": id_reporte,
            "folio": _texto(fila.get("Folio"), 20),
            "cliente": _texto(fila.get("Cliente"), MAX_CLIENTE),
            "tecnico": _texto(fila.get("Tecnico"), MAX_TECNICO),
            "fecha": fecha.strftime("%Y-%m-%d") if hasattr(fecha, "strftime")
                     else _texto(fecha, 10),
            "dias_sin_firma": max(dias, 0),
            "enlace": f"{FIELD_URL}/reportes/{id_reporte}",
            "enlace_firma": f"{FIELD_URL}/reportes/{id_reporte}/firma-remota",
        })
    return salida


# ─── Entrada ─────────────────────────────────────────────────────────────────
def en_curso(chat_id, conn=None):
    """True si el chat tiene un reporte a medias."""
    try:
        return bool(_leer_estado(chat_id, conn))
    except Exception:
        return False


def cancelar(chat_id, conn=None):
    """
    Cierra la acción en curso sin escribir en Field.

    La usa el webhook cuando la persona pide otra consulta en medio del flujo.
    True si había una acción que cerrar.
    """
    try:
        estado = _leer_estado(chat_id, conn)
    except Exception as exc:
        _log(f"no se pudo leer la acción para cancelarla: {exc}")
        return False
    if not estado:
        return False
    _cerrar(estado, PASO_CANCELADO, "interrumpido por otra consulta", "",
            estado.get("datos") or {}, conn)
    return True


def atender(datos, persona=None, conn=None, adjunto=None):
    """
    Devuelve la respuesta del reporte, o None si no hay nada que atender.

    `persona` es la fila de `HUB_UsuariosWhatsapp`/`HUB_Users` ya resuelta.
    Si se omite, se resuelve por el teléfono. Un desconocido devuelve None
    siempre: solo se escribe a nombre de alguien registrado.
    """
    datos = datos or {}
    chat_id = str(datos.get("chat_id") or "").strip()
    if not chat_id:
        return None

    usuario = persona if persona is not None else _resolver_persona(
        datos.get("telefono"))
    id_usuario = _id_usuario(usuario)
    if not id_usuario:
        return None

    if str(chat_id).endswith("@g.us"):
        return None

    texto = _texto(datos.get("texto"))
    norm = _normalizar(texto)
    quiere_reporte = pide(texto)

    try:
        estado = _leer_estado(chat_id, conn)

        if estado and _es_cancelar(norm):
            return _cerrar(estado, PASO_CANCELADO, "cancelado por la persona",
                           TEXTO_CANCELADO, estado.get("datos") or {}, conn)

        if estado:
            modo = (estado.get("datos") or {}).get("modo")
            if str(modo) == MODO_CERRAR:
                return _continuar_cerrar(estado, usuario, texto, norm, conn)
            return _continuar_crear(estado, usuario, texto, norm, adjunto,
                                    conn)

        datos_mensaje = {"chat_id": chat_id}

        if _pide_cerrar(norm):
            return _iniciar_cerrar(datos_mensaje, usuario, texto, conn)
        if _pide_firma(norm):
            return _iniciar_firma(datos_mensaje, usuario, texto, conn)
        if _pide_pdf(norm):
            return _iniciar_pdf(datos_mensaje, usuario, texto, conn)
        if _pide_crear(norm):
            return _iniciar_crear(datos_mensaje, usuario, texto, conn, adjunto)

        if adjunto is not None:
            if adjunto.get("error"):
                return TEXTO_FOTO_GRANDE
            if _imagen(adjunto):
                # Una foto suelta sin flujo abierto no crea un reporte a
                # ciegas: el bot de reglas decide qué hacer con ella.
                return None
    except Exception as exc:
        _log(f"la acción de reportes falló y se ignora: {exc}")
        if quiere_reporte:
            return TEXTO_FALLO
        return None

    return None
