"""
wa_vales_solicitud.py — solicitar un vale de gasolina por WhatsApp
==================================================================

Lo que la persona hace por WhatsApp tiene que quedar **igual** que si lo
hubiera hecho en Field: misma tabla (`HUB_SolicitudVales`), mismas
validaciones, mismo `IdSolicitante` (resuelto por teléfono), mismo estado
inicial y los mismos efectos. El worker de Go Vale procesa la fila después,
igual que con un vale capturado en la app.

La referencia es `field/api/routers/vales.py: crear_vale`:

- un vale por vehículo por día (`PENDIENTE`, `APROBADO` o `GENERADO`);
- saldo de Go Vale mayor o igual a $500 (sin revelar cuánto hay);
- `Cantidad = 1`, `MontoUnit = 500.00` y la descripción por defecto
  «Vale de gasolina» si no viene;
- placa leída de `HUB_Automoviles`;
- el INSERT va sin `Estatus` (la base pone `PENDIENTE`) y luego se evalúan
  los criterios de auto-aprobación de Field: si pasan, queda `APROBADO`;
- folio `VL-00042`.

Los kilómetros no se preguntan porque Field ya no los manda al crear el vale
(`POST /vales` va sin `kilometros`; se llenan después, al registrar el
ticket). Si algún día Field los exige, se piden aquí y se pasan al INSERT.

Flujo (una fila de `HUB_BotAcciones` con `Accion = 'solicitud_vale'` guarda en
qué paso va el chat):

    monto  ->  vehículo (el asignado, si lo hay)  ->  cliente  ->  motivo
           ->  resumen + «sí»  ->  se guarda

- Se activa con «solicitar vale», «necesito un vale», «quiero vales».
- «no» / «cancelar» en cualquier paso cancela y no toca nada.
- La confirmación es explícita: sin «sí» no se escribe en Field.
- Solo usuarios registrados. En grupos no se atiende.
- El vehículo por omisión es el asignado; si la persona escribe placa o
  modelo se busca en `HUB_Automoviles`, se confirma antes de usarlo y, si hay
  ambigüedad, se pide la placa.
- Si no hay vehículo asignado (y no se dio uno válido), si el monto pedido es
  más de un vale, si el vehículo ya tiene vale hoy o si no hay saldo, se
  explica y no se guarda.

Contrato:

    atender(datos, persona=None, conn=None) -> str | None
    pide(texto) -> bool

`datos` es lo que arma `panel/wa_webhook._extraer` (`chat_id`, `telefono`,
`texto`, `tipo`). `None` significa "no hay acción": el bot sigue con sus
reglas.

Cualquier fallo de base se traga aquí: el mensaje ya quedó guardado y el
webhook tiene que responder 200.

    python -m py_compile wa_vales_solicitud.py
    python -m unittest tests.test_wa_vales_solicitud -v
"""
import json
import re
import unicodedata

from tz_mx import now_mx

ACCION = "solicitud_vale"

PASO_CAPTURA = "captura"
PASO_CONFIRMAR = "confirmar"
PASO_HECHO = "hecho"
PASO_CANCELADO = "cancelado"
PASO_DUPLICADO = "duplicado"
PASO_ERROR = "error"

# Un paso final deja la fila como bitácora y el chat sin acción en curso.
FINALES = frozenset({PASO_HECHO, PASO_CANCELADO, PASO_DUPLICADO, PASO_ERROR})

# Una conversación a medias de hace más de esto ya no es la misma intención.
VIGENCIA_HORAS = 2

# Los mismos valores que `field/api/routers/vales.py`.
MONTO_UNITARIO = 500.0
DESCRIPCION_POR_DEFECTO = "Vale de gasolina"
DESCRIPCION_MIN = 5
ESTATUS_PENDIENTE = "PENDIENTE"
ESTATUS_APROBADO = "APROBADO"

MAX_TEXTO = 800
MAX_CLIENTE = 120
MAX_DESCRIPCION = 200

# ─── Textos (sin emojis) ─────────────────────────────────────────────────────
TEXTO_MONTO = ("Con gusto te levanto la solicitud del vale. En Field el vale "
               "es de $500.00 y va uno por vehículo al día. "
               "¿Confirmas un vale de $500.00?")
TEXTO_VARIOS = ("Field solo levanta un vale de $500.00 por vehículo al día, "
                "así que no puedo pedir {cantidad} en una sola solicitud. "
                "Cuando se gaste el de hoy me pides el siguiente. "
                "¿Confirmas uno de $500.00?")
TEXTO_MONTO_INVALIDO = ("El vale de Field es de $500.00 exactos. "
                        "¿Confirmas uno de $500.00?")
TEXTO_CLIENTE = ("¿Para qué cliente es el vale? Escríbeme el nombre como "
                 "aparece en el catálogo de Field.")
TEXTO_CLIENTE_CONFIRMA = ("Encontré este cliente: {cliente}. "
                          "¿Es el correcto? Responde «sí» o «no».")
TEXTO_CLIENTE_OTRO = ("Va, dime otra parte del nombre del cliente y lo "
                      "busco de nuevo.")
TEXTO_DESCRIPCION = ("¿Cuál es el motivo o servicio? Escríbelo en al menos "
                     "5 caracteres, como en Field.")
TEXTO_DESCRIPCION_CORTA = ("El motivo debe tener al menos 5 caracteres, como "
                           "en Field. ¿Me lo escribes completo?")
TEXTO_SIN_VEHICULO = ("No tienes un vehículo asignado en Field, así que no "
                      "puedo levantar la solicitud del vale. Pide que te "
                      "asignen uno y me lo vuelves a pedir.")
TEXTO_SIN_CLIENTE = ("No encontré el cliente «{cliente}» en el catálogo de "
                     "Field. ¿Cómo aparece exactamente?")
TEXTO_CLIENTE_AMBIGUO = ("Hay varios clientes que coinciden con «{cliente}». "
                         "¿Me escribes el nombre completo?")
TEXTO_VEHICULO = ("¿Con qué vehículo es el vale? Escríbeme la placa o la marca "
                  "y modelo como aparecen en Field.")
TEXTO_VEHICULO_CONFIRMA = ("Encontré este vehículo: {vehiculo}. "
                           "¿Es el correcto? Responde «sí» o «no».")
TEXTO_VEHICULO_AMBIGUO = ("Hay varios vehículos que coinciden con «{texto}». "
                          "¿Me escribes la placa completa?")
TEXTO_VEHICULO_SIN_ASIGNAR = ("No encontré «{texto}» y no tienes un vehículo "
                              "asignado. ¿Me escribes la placa tal como viene "
                              "en Field?")
TEXTO_CANCELADO = "Cancelé la solicitud del vale. No se guardó nada."
TEXTO_NO_GUARDE = "No pude guardar la solicitud: {motivo} No se registró nada."

# Mismo texto que devuelve Field cuando el monedero no alcanza.
TEXTO_SIN_SALDO = ("No hay saldo disponible en OxxoGas para generar vales. "
                   "Contacta al administrador.")
# Mismo texto que devuelve Field para un vehículo que ya tiene vale hoy.
TEXTO_DUP_VEHICULO = ("Este vehículo ya tiene un vale registrado hoy (#{id}). "
                      "Solo se permite un vale por vehículo por día. "
                      "No levanté otro.")
TEXTO_DUP_PROPIO = ("Ya tienes una solicitud pendiente hoy con ese mismo "
                    "vehículo (#{id}). No la levanté otra vez.")

AFIRMATIVOS = frozenset({
    "si", "sí", "confirmo", "confirmar", "correcto", "va", "ok", "okay",
    "dale", "adelante", "mandalo", "mándalo", "enviar", "enviarlo",
})
NEGATIVOS = frozenset({
    "no", "cancelar", "cancela", "cancelalo", "nel", "mejor no",
    "no gracias", "no, gracias",
})

# Verbos de alta: «necesito un vale» sí es una solicitud; «¿cuántos vales
# tengo?» es una consulta y la sigue contestando `wa_consultas`.
VERBOS = ("solicitar", "solicito", "necesito", "quiero", "ocupo", "pido",
          "pedir", "sacar", "levantar", "tramitar")

# Palabras que delatan una consulta, no una solicitud.
CONSULTA = frozenset({"cuantos", "pendientes", "debe", "deben", "tiene",
                      "tienen", "saldo", "historial"})

RE_NUMERO = re.compile(r"\d[\d,]*(?:\.\d{1,2})?")

# «solicitar vale para Hussmann proyecto HiPot»: el disparo y lo que sigue.
RE_SOLICITUD = re.compile(
    r"^\s*(?:hola[,\s]+)?(?:por\s+favor[,\s]+)?"
    r"(?:solicitar|solicito|necesito|quiero|ocupo|pido|pedir|sacar|levantar|"
    r"tramitar)\s+(?:un\s+|unos\s+)?vales?\b", re.I)
# Campos con etiqueta: «cliente: Hussmann, proyecto: HiPot».
RE_ETIQUETA = re.compile(
    r"\b(cliente|proyecto|motivo|servicio|vehiculo|auto|automovil|placas|monto)"
    r"\s*[:=]\s*([^,;\n]+)", re.I)


def _log(mensaje):
    print(f"[wa_vales_solicitud] {mensaje}", flush=True)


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


def _es_cancelar(norm):
    return norm in NEGATIVOS or norm.startswith("cancel")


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


def pide(texto):
    """
    True si el mensaje pide levantar un vale («solicitar vale», «necesito un
    vale», «quiero vales»).

    No confunde las consultas: «mis vales», «vales pendientes» o «¿cuántos
    vales tiene Héctor?» se quedan con `wa_consultas` y `wa_politicas`.
    """
    norm = _normalizar(texto)
    palabras = set(norm.split())
    if not ({"vale", "vales"} & palabras):
        return False
    if "mis vales" in norm or (CONSULTA & palabras):
        return False
    return any(verbo in palabras for verbo in VERBOS)


def _cantidad_de_monto(texto):
    """
    Cuántos vales de $500 pide el mensaje, o None si no menciona monto.

    `500` y `$500` son uno; `1,000` son dos (y el flujo los rechaza, porque
    Field solo permite uno por vehículo al día); un monto que no es múltiplo
    de 500 devuelve 0.
    """
    numeros = RE_NUMERO.findall(str(texto or ""))
    if not numeros:
        return None
    try:
        valor = float(numeros[0].replace(",", ""))
    except ValueError:
        return None
    if valor <= 0:
        return 0
    if valor % MONTO_UNITARIO != 0:
        return 0
    return max(1, int(valor // MONTO_UNITARIO))


def _interpretar(texto):
    """
    Saca cliente, proyecto y vehículo de un solo mensaje.

    Acepta las dos formas:

        solicitar vale para Hussmann proyecto HiPot y VTech
        solicitar vale, cliente: Hussmann, proyecto: HiPot, vehiculo: TDX-777-B

    Devuelve `{vales, cliente, descripcion, vehiculo}` con lo que se entendió;
    las claves que falten se preguntan después, una por una.
    """
    crudo = _texto(texto)
    resto = RE_SOLICITUD.sub(" ", crudo)
    resto = re.sub(r"^\s*(?:para|de|del)\s+", "", resto, flags=re.I)
    datos = {"vales": 1, "cliente": "", "descripcion": "", "vehiculo": "",
             "monto_dicho": False}

    for clave, valor in RE_ETIQUETA.findall(resto):
        clave = clave.lower()
        valor = _texto(valor, MAX_DESCRIPCION)
        if clave == "cliente":
            datos["cliente"] = valor[:MAX_CLIENTE]
        elif clave == "monto":
            cantidad = _cantidad_de_monto(valor)
            if cantidad is not None:
                datos["vales"] = cantidad
                datos["monto_dicho"] = True
        elif clave in ("vehiculo", "auto", "automovil", "placas"):
            datos["vehiculo"] = valor[:80]
        else:
            datos["descripcion"] = valor
    resto = RE_ETIQUETA.sub(" ", resto).strip(" ,;.-")

    if not datos["cliente"] and resto:
        # «Hussmann proyecto HiPot y VTech»: el cliente va antes de «proyecto».
        marca = re.search(r"\b(?:proyecto|servicio|motivo)\b\s*(.*)$", resto,
                          re.I)
        if marca:
            datos["cliente"] = resto[:marca.start()].strip(" ,;.-")
            if not datos["descripcion"]:
                datos["descripcion"] = marca.group(1).strip(" ,;.-")
        else:
            partes = [p.strip(" ,;.-") for p in re.split(r"[,;]", resto)
                      if p.strip(" ,;.-")]
            if partes:
                datos["cliente"] = partes[0]
                if len(partes) > 1 and not datos["descripcion"]:
                    datos["descripcion"] = ", ".join(partes[1:])

    if not datos.get("monto_dicho"):
        # El monto se busca en lo que queda tras quitar las etiquetas: una
        # placa como XYZ-987 no es un monto y no debe invalidar el vale.
        cantidad = _cantidad_de_monto(resto)
        if cantidad is not None:
            datos["vales"] = cantidad
    return datos


# ─── Estado de la conversación ───────────────────────────────────────────────
def _conexion():
    """Conexión compartida del hilo (NO cerrar). Los tests la doblan."""
    import eccsa_db
    return eccsa_db.get_connection()


def _leer_estado(chat_id, conn=None):
    """
    Fila más reciente del chat para ESTA acción, si sigue viva.

    Se filtra por `Accion` porque `HUB_BotAcciones` es compartida con la fase 5
    (el ticket de OxxoGas): sin el filtro, un chat a medias de una acción se
    leería como si fuera de la otra.
    """
    conexion = conn if conn is not None else _conexion()
    try:
        cur = conexion.cursor(as_dict=True)
    except TypeError:
        # Conexión de prueba que no admite filas por nombre: no hay estado que
        # leer y este mensaje no pertenece a la solicitud.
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


# ─── Consultas de apoyo (mismo camino que la app) ────────────────────────────

# Mismo SQL que `crear_vale` de Field.
SQL_VALE_HOY = """
    SELECT TOP 1 Id, IdSolicitante, Descripcion
    FROM HUB_SolicitudVales
    WHERE IdAutomovil = %s
      AND CAST(FechaSolicitud AS DATE) = CAST(GETDATE() AS DATE)
      AND Estatus IN ('PENDIENTE', 'APROBADO', 'GENERADO')
    ORDER BY Id DESC
"""

SQL_SALDO = "SELECT Valor FROM HUB_Config WHERE Clave = 'govale_saldo'"

SQL_PLACA = "SELECT Placas FROM HUB_Automoviles WHERE Id = %s"

SQL_CLIENTE_EXACTO = (
    "SELECT TOP 2 IdCliente, Cliente FROM clientes "
    "WHERE UPPER(LTRIM(RTRIM(Cliente))) = UPPER(LTRIM(RTRIM(%s))) "
    "ORDER BY Cliente"
)

SQL_CLIENTE_PARECIDO = (
    "SELECT TOP 2 IdCliente, Cliente FROM clientes "
    "WHERE UPPER(Cliente) LIKE UPPER(%s) "
    "ORDER BY Cliente"
)

# El INSERT es el de `field/api/routers/vales.py`, carácter por carácter:
# un vale, $500 y la descripción por defecto. `Estatus` no se escribe: la base
# pone `PENDIENTE` y la auto-aprobación lo cambia como en Field.
SQL_INSERT = """
    INSERT INTO HUB_SolicitudVales
    (IdSolicitante, IdAutomovil, IdCliente, Placa, Descripcion, Cantidad, MontoUnit, Notas, Kilometros)
    VALUES (%s, %s, %s, %s, %s, 1, 500.00, %s, %s);
    SELECT SCOPE_IDENTITY();
"""

SQL_APROBAR = """
    UPDATE HUB_SolicitudVales
    SET Estatus = 'APROBADO', IdAprobador = %s, FechaAprobado = GETDATE()
    WHERE Id = %s
"""


SQL_BUSCAR_AUTO = """
    SELECT TOP 2 Id, MarcaModelo, Placas
    FROM HUB_Automoviles
    WHERE Placas LIKE %s OR MarcaModelo LIKE %s
    ORDER BY Id
"""


def _nombre_vehiculo(vehiculo):
    """«Nissan NP300 ABC-123» a partir del dict del vehículo."""
    vehiculo = vehiculo or {}
    return " ".join(
        parte for parte in (str(vehiculo.get("marca") or "").strip(),
                            str(vehiculo.get("placas") or "").strip())
        if parte)


def _buscar_vehiculos(texto, conn=None):
    """
    Vehículos de `HUB_Automoviles` que coinciden con la placa o el modelo.

    Devuelve la lista (vacía, uno o varios). Varios significa ambigüedad y el
    flujo pide la placa en vez de adivinar: un vale con el vehículo equivocado
    se cobra al auto equivocado.
    """
    texto = _texto(texto, 80)
    if not texto:
        return []
    conexion = conn if conn is not None else _conexion()
    try:
        with conexion.cursor(as_dict=True) as cur:
            patron = f"%{texto}%"
            cur.execute(SQL_BUSCAR_AUTO, (patron, patron))
            filas = cur.fetchall() or []
    except Exception as exc:
        _log(f"no se pudo buscar el vehículo {texto}: {exc}")
        return []
    return [{"id": fila.get("Id"),
             "marca": str(fila.get("MarcaModelo") or "").strip(),
             "placas": str(fila.get("Placas") or "").strip()}
            for fila in filas]


def _vehiculo_por_texto(texto, conn=None):
    """Auto por placa o marca/modelo, o None si no hay una sola coincidencia."""
    filas = _buscar_vehiculos(texto, conn)
    return filas[0] if len(filas) == 1 else None


def _vehiculo(id_usuario, conn=None):
    """Auto asignado, por la misma consulta que usa el kilometraje."""
    try:
        import wa_bot
        conexion = conn if conn is not None else _conexion()
        return wa_bot.auto_asignado(conexion, id_usuario)
    except Exception as exc:
        _log(f"no se pudo leer el vehículo de {id_usuario}: {exc}")
        return None


def _cliente(nombre, conn=None):
    """
    Cliente del catálogo de Field, o `(None, motivo)`.

    Primero por nombre exacto (sin distinguir mayúsculas) y, si no hay, por
    coincidencia parcial. Si varios coinciden se devuelve ambigüedad en vez de
    adivinar: un vale con el cliente equivocado se cobra a quien no es.
    """
    nombre = _texto(nombre, MAX_CLIENTE)
    if not nombre:
        return None, "vacio"
    conexion = conn if conn is not None else _conexion()
    exacto = True
    try:
        with conexion.cursor(as_dict=True) as cur:
            cur.execute(SQL_CLIENTE_EXACTO, (nombre,))
            filas = cur.fetchall() or []
            if not filas:
                exacto = False
                cur.execute(SQL_CLIENTE_PARECIDO, (f"%{nombre}%",))
                filas = cur.fetchall() or []
    except Exception as exc:
        _log(f"no se pudo buscar el cliente {nombre}: {exc}")
        return None, "base"
    if not filas:
        return None, "no_existe"
    if len(filas) > 1:
        return None, "ambiguo"
    fila = filas[0]
    return {"id": str(fila.get("IdCliente") or "").strip(),
            "nombre": str(fila.get("Cliente") or "").strip(),
            "exacto": exacto}, ""


def _vale_hoy(id_automovil, conn=None):
    """Vale del vehículo hoy (la regla de Field), o None."""
    conexion = conn if conn is not None else _conexion()
    with conexion.cursor(as_dict=True) as cur:
        cur.execute(SQL_VALE_HOY, (int(id_automovil),))
        return cur.fetchone()


def _saldo(conn=None):
    """Saldo de Go Vale; 0.0 si la clave no está o no es un número."""
    conexion = conn if conn is not None else _conexion()
    with conexion.cursor() as cur:
        cur.execute(SQL_SALDO)
        fila = cur.fetchone()
    try:
        return float(fila[0]) if fila and fila[0] else 0.0
    except (TypeError, ValueError):
        return 0.0


def _placa(id_automovil, conn=None):
    """Placa del vehículo, o cadena vacía (igual que Field)."""
    conexion = conn if conn is not None else _conexion()
    with conexion.cursor() as cur:
        cur.execute(SQL_PLACA, (int(id_automovil),))
        fila = cur.fetchone()
    return str(fila[0] or "").strip() if fila else ""


def _insertar(datos, id_usuario, placa, conn):
    """INSERT de Field + commit. Devuelve el Id nuevo."""
    conexion = conn if conn is not None else _conexion()
    cur = conexion.cursor()
    try:
        cur.execute(SQL_INSERT, (
            id_usuario, datos["vehiculo"]["id"], datos["cliente"]["id"],
            placa, datos["descripcion"], "", None))
        fila = cur.fetchone()
        nuevo = fila[0] if fila else None
        conexion.commit()
        return int(nuevo)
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


def _evaluar_criterios(conn, id_usuario, id_automovil):
    """
    Criterios de auto-aprobación, copiados de Field (`_evaluar_criterios`).

    Devuelve `(aprobado, motivos)`. Un fallo de lectura se trata como "no
    aprobado": la solicitud queda PENDIENTE para que la revise una persona.
    """
    conexion = conn if conn is not None else _conexion()
    motivos = []
    try:
        with conexion.cursor(as_dict=True) as cur:
            cur.execute(
                "SELECT TOP 1 FechaAprobado FROM HUB_SolicitudVales "
                "WHERE IdSolicitante = %s AND Estatus = 'GENERADO' "
                "ORDER BY FechaAprobado DESC", (id_usuario,))
            fila = cur.fetchone()
            if fila and fila.get("FechaAprobado"):
                from datetime import datetime
                if (datetime.now() - fila["FechaAprobado"]).days < 1:
                    motivos.append("cooldown usuario")

            cur.execute(
                "SELECT TOP 1 FechaAprobado FROM HUB_SolicitudVales "
                "WHERE IdAutomovil = %s AND Estatus = 'GENERADO' "
                "ORDER BY FechaAprobado DESC", (id_automovil,))
            fila = cur.fetchone()
            if fila and fila.get("FechaAprobado"):
                from datetime import datetime
                if (datetime.now() - fila["FechaAprobado"]).days < 1:
                    motivos.append("cooldown vehículo")

            cur.execute(
                "SELECT COUNT(*) AS Total FROM HUB_SolicitudVales "
                "WHERE IdSolicitante = %s "
                "AND Estatus IN ('APROBADO', 'GENERADO') "
                "AND FechaSolicitud > DATEADD(DAY, -7, GETDATE())",
                (id_usuario,))
            total = (cur.fetchone() or {}).get("Total", 0)
            if total >= 4:
                motivos.append("límite semanal usuario")

            cur.execute(
                "SELECT COUNT(*) AS Total FROM HUB_SolicitudVales "
                "WHERE IdAutomovil = %s "
                "AND Estatus IN ('APROBADO', 'GENERADO') "
                "AND FechaSolicitud > DATEADD(DAY, -7, GETDATE())",
                (id_automovil,))
            total = (cur.fetchone() or {}).get("Total", 0)
            if total >= 4:
                motivos.append("límite semanal vehículo")
    except Exception as exc:
        _log(f"sin criterios de auto-aprobación: {exc}")
        return False, ["sin evaluar"]
    return (len(motivos) == 0, motivos)


def _aprobar(conn, vale_id, id_usuario):
    """Marca la solicitud como APROBADA, igual que Field."""
    conexion = conn if conn is not None else _conexion()
    with conexion.cursor() as cur:
        cur.execute(SQL_APROBAR, (id_usuario, int(vale_id)))
        conexion.commit()


def _avisar(usuario, datos):
    """Aviso de Telegram de la solicitud, como lo manda Field. Best effort."""
    try:
        from api.telegram_hub import alertar_vale
        alertar_vale(
            (usuario or {}).get("nombre") or "",
            (datos.get("vehiculo") or {}).get("id"),
            (datos.get("cliente") or {}).get("id"),
            datos.get("descripcion") or DESCRIPCION_POR_DEFECTO,
            f"{MONTO_UNITARIO:.2f}")
    except Exception as exc:
        _log(f"sin aviso de Telegram: {exc}")


# ─── Validaciones compartidas con la app ─────────────────────────────────────
def _problema(datos, usuario, conn):
    """
    El texto que impide guardar, o None. Son las validaciones de Field:
    un vale por vehículo por día y saldo suficiente (sin revelar el saldo).
    """
    id_usuario = _id_usuario(usuario)
    vehiculo = datos.get("vehiculo") or {}
    try:
        previo = _vale_hoy(vehiculo.get("id"), conn)
    except Exception as exc:
        _log(f"no se pudo revisar el vale de hoy: {exc}")
        return None
    if previo:
        try:
            mismo = int(previo.get("IdSolicitante") or 0) == int(id_usuario)
        except (TypeError, ValueError):
            mismo = False
        plantilla = TEXTO_DUP_PROPIO if mismo else TEXTO_DUP_VEHICULO
        return PASO_DUPLICADO, plantilla.format(id=previo.get("Id"))

    try:
        saldo = _saldo(conn)
    except Exception as exc:
        _log(f"no se pudo leer el saldo de Go Vale: {exc}")
        saldo = MONTO_UNITARIO          # la app tampoco bloquea por un fallo
    if saldo < MONTO_UNITARIO:
        return PASO_ERROR, TEXTO_SIN_SALDO
    return None


# ─── Pasos del flujo ─────────────────────────────────────────────────────────
def _siguiente(datos):
    """`(paso, qué se está pidiendo)` según lo que falte, en el orden de Field."""
    if not datos.get("vales"):
        return PASO_CAPTURA, "monto"
    if not datos.get("cliente"):
        return PASO_CAPTURA, "cliente"
    if not datos.get("descripcion"):
        return PASO_CAPTURA, "descripcion"
    return PASO_CONFIRMAR, ""


def _resumen(datos):
    vehiculo = datos.get("vehiculo") or {}
    marca = " ".join(
        parte for parte in (str(vehiculo.get("marca") or "").strip(),
                            str(vehiculo.get("placas") or "").strip())
        if parte)
    cliente = (datos.get("cliente") or {}).get("nombre") or ""
    lineas = ["Voy a levantar esta solicitud de vale:", ""]
    lineas.append(f"Monto: ${MONTO_UNITARIO:,.2f} (un vale)")
    lineas.append(f"Vehículo: {marca or '(falta)'}")
    lineas.append(f"Cliente: {cliente or '(falta)'}")
    lineas.append(f"Motivo: {datos.get('descripcion') or '(falta)'}")
    lineas.append("")
    lineas.append("Responde «sí» para enviarla o «no» para cancelar.")
    return "\n".join(lineas)


def _pregunta(paso, espera, datos):
    if paso == PASO_CONFIRMAR:
        return _resumen(datos)
    if espera == "monto":
        return TEXTO_MONTO
    if espera == "cliente":
        vehiculo = datos.get("vehiculo") or {}
        marca = " ".join(
            parte for parte in (str(vehiculo.get("marca") or "").strip(),
                                str(vehiculo.get("placas") or "").strip())
            if parte)
        aviso = ""
        if datos.get("cliente_error") == "ambiguo":
            aviso = "\n\nHay varios clientes con ese nombre; escribe el completo."
        elif datos.get("cliente_error") == "no_existe":
            aviso = "\n\nNo encontré ese cliente; escribe otra parte del nombre."
        ayuda = ("\n\nTambién puedes mandarlo todo en un mensaje: "
                 "«cliente: Hussmann, proyecto: HiPot».")
        if marca:
            return (f"Usaré el {marca} que tienes asignado en Field.\n\n"
                    f"{TEXTO_CLIENTE}{aviso}{ayuda}")
        return f"{TEXTO_CLIENTE}{aviso}{ayuda}"
    return TEXTO_DESCRIPCION


def _guardar_estado(estado, usuario, paso, datos, conn):
    """Guarda el avance sin romper el turno si la escritura falla."""
    try:
        _escribir_estado(estado.get("chat_id"), _id_usuario(usuario), paso,
                         datos, conn, estado_id=estado.get("id"))
    except Exception as exc:
        _log(f"no se pudo guardar el paso {paso}: {exc}")


def _avanzar(estado, usuario, datos, conn):
    """Guarda el avance y devuelve la siguiente pregunta (o el cierre)."""
    vales = datos.get("vales")
    if vales is not None and vales > 1:
        datos["espera"] = "monto"
        try:
            _escribir_estado(estado.get("chat_id"), _id_usuario(usuario),
                             PASO_CAPTURA, datos, conn,
                             estado_id=estado.get("id"))
        except Exception as exc:
            _log(f"no se pudo pedir un solo vale: {exc}")
        return TEXTO_VARIOS.format(cantidad=vales)
    if vales is not None and vales <= 0:
        datos["espera"] = "monto"
        try:
            _escribir_estado(estado.get("chat_id"), _id_usuario(usuario),
                             PASO_CAPTURA, datos, conn,
                             estado_id=estado.get("id"))
        except Exception as exc:
            _log(f"no se pudo repetir el monto: {exc}")
        return TEXTO_MONTO_INVALIDO

    if datos.get("vales") and not datos.get("vehiculo"):
        # Si la persona escribió placa o modelo, se busca en HUB_Automoviles.
        # Con una sola coincidencia se propone y se confirma; con varias se
        # pide la placa. Sin coincidencia se cae al vehículo asignado.
        texto_auto = datos.pop("vehiculo_texto", None)
        if texto_auto:
            candidatos = _buscar_vehiculos(texto_auto, conn)
            if len(candidatos) == 1:
                datos["vehiculo_candidato"] = candidatos[0]
                datos["espera"] = "confirmar_vehiculo"
                _guardar_estado(estado, usuario, PASO_CAPTURA, datos, conn)
                return TEXTO_VEHICULO_CONFIRMA.format(
                    vehiculo=_nombre_vehiculo(candidatos[0]))
            if candidatos:
                datos["espera"] = "vehiculo"
                _guardar_estado(estado, usuario, PASO_CAPTURA, datos, conn)
                return TEXTO_VEHICULO_AMBIGUO.format(texto=texto_auto)
        vehiculo = _vehiculo(_id_usuario(usuario), conn)
        if not vehiculo:
            if texto_auto:
                datos["espera"] = "vehiculo"
                _guardar_estado(estado, usuario, PASO_CAPTURA, datos, conn)
                return TEXTO_VEHICULO_SIN_ASIGNAR.format(texto=texto_auto)
            return _cerrar(estado, PASO_ERROR, "sin vehículo asignado",
                           TEXTO_SIN_VEHICULO, datos, conn)
        datos["vehiculo"] = vehiculo

    # El cliente puede venir del primer mensaje. Se resuelve una sola vez y se
    # confirma antes de usarlo, igual que cuando se escribe en el paso.
    if datos.get("cliente_nombre") and not datos.get("cliente"):
        nombre = datos.pop("cliente_nombre")
        cliente, motivo = _cliente(nombre, conn)
        if cliente:
            datos["cliente_candidato"] = cliente
            datos["espera"] = "confirmar_cliente"
            try:
                _escribir_estado(estado.get("chat_id"), _id_usuario(usuario),
                                 PASO_CAPTURA, datos, conn,
                                 estado_id=estado.get("id"))
            except Exception as exc:
                _log(f"no se pudo pedir la confirmación del cliente: {exc}")
            return TEXTO_CLIENTE_CONFIRMA.format(cliente=cliente["nombre"])
        datos["cliente_error"] = motivo

    paso, espera = _siguiente(datos)
    if paso == PASO_CONFIRMAR:
        problema = _problema(datos, usuario, conn)
        if problema:
            cierre, texto = problema
            return _cerrar(estado, cierre, texto, texto, datos, conn)

    datos["espera"] = espera or None
    try:
        _escribir_estado(estado.get("chat_id"), _id_usuario(usuario), paso,
                         datos, conn, estado_id=estado.get("id"))
    except Exception as exc:
        _log(f"no se pudo guardar el paso {paso}: {exc}")
    return _pregunta(paso, espera, datos)


def _crear(usuario, datos, conn):
    """
    Inserta como Field (`crear_vale`) y devuelve `(ok, info|texto)`.

    Vuelve a validar antes de escribir: entre el resumen y el «sí» pudo
    aparecer otro vale del mismo vehículo.
    """
    id_usuario = _id_usuario(usuario)
    problema = _problema(datos, usuario, conn)
    if problema:
        return False, problema

    try:
        placa = _placa(datos["vehiculo"]["id"], conn)
        nuevo = _insertar(datos, id_usuario, placa, conn)
    except Exception as exc:
        _log(f"no se pudo insertar la solicitud: {exc}")
        return False, (PASO_ERROR, TEXTO_NO_GUARDE.format(
            motivo="hubo un error al guardar."))

    aprobado = False
    try:
        aprobado, _motivos = _evaluar_criterios(conn, id_usuario,
                                                datos["vehiculo"]["id"])
        if aprobado:
            _aprobar(conn, nuevo, id_usuario)
    except Exception as exc:
        _log(f"sin auto-aprobación del vale {nuevo}: {exc}")

    return True, {"id": nuevo, "folio": f"VL-{nuevo:05d}",
                  "estatus": ESTATUS_APROBADO if aprobado
                  else ESTATUS_PENDIENTE}


def _texto_exito(info, datos):
    cliente = (datos.get("cliente") or {}).get("nombre") or ""
    vehiculo = datos.get("vehiculo") or {}
    auto = " ".join(
        parte for parte in (str(vehiculo.get("marca") or "").strip(),
                            str(vehiculo.get("placas") or "").strip())
        if parte)
    base = (f"¡Listo! Tu vale {info['folio']} por "
            f"${MONTO_UNITARIO:,.2f} para {cliente} quedó registrado con el "
            f"vehículo {auto}. ")
    if info.get("estatus") == ESTATUS_APROBADO:
        return base + ("Ya está aprobado; en unos minutos podrás usarlo en "
                       "OxxoGas.")
    return base + ("Está pendiente de aprobación; en cuanto lo aprueben podrás "
                   "usarlo en OxxoGas.")


def _iniciar(datos_mensaje, usuario, texto, conn):
    """Arranca la solicitud con lo que ya venga dicho en el mensaje."""
    estado = {"id": None, "paso": "", "datos": {},
              "chat_id": datos_mensaje.get("chat_id"),
              "id_usuario": _id_usuario(usuario)}
    dicho = _interpretar(texto)
    datos = {"vales": dicho.get("vales"), "vehiculo": None, "cliente": None,
             "descripcion": dicho.get("descripcion") or None}
    if dicho.get("cliente"):
        datos["cliente_nombre"] = dicho["cliente"]
    if dicho.get("vehiculo"):
        datos["vehiculo_texto"] = dicho["vehiculo"]
    return _avanzar(estado, usuario, datos, conn)


def _continuar(estado, usuario, texto, norm, conn):
    """Sigue el flujo con lo que acaba de escribir la persona."""
    datos = dict(estado.get("datos") or {})
    paso = estado.get("paso")
    espera = datos.get("espera")

    if paso == PASO_CONFIRMAR:
        if _afirmativo(norm):
            return _ejecutar(estado, usuario, datos, conn)
        # Sin «sí» no se escribe: se repite el resumen.
        return _resumen(datos)

    if espera == "confirmar_vehiculo":
        candidato = datos.get("vehiculo_candidato") or {}
        if _afirmativo(norm) and candidato.get("id"):
            datos["vehiculo"] = candidato
            datos.pop("vehiculo_candidato", None)
            return _avanzar(estado, usuario, datos, conn)
        datos.pop("vehiculo_candidato", None)
        datos["espera"] = "vehiculo"
        _guardar_estado(estado, usuario, PASO_CAPTURA, datos, conn)
        return TEXTO_VEHICULO

    if espera == "vehiculo":
        if not _texto(texto, 80):
            return TEXTO_VEHICULO
        datos["vehiculo_texto"] = _texto(texto, 80)
        return _avanzar(estado, usuario, datos, conn)

    if espera == "confirmar_cliente":
        candidato = datos.get("cliente_candidato") or {}
        if _afirmativo(norm) and candidato.get("id"):
            datos["cliente"] = candidato
            datos.pop("cliente_candidato", None)
            return _avanzar(estado, usuario, datos, conn)
        datos.pop("cliente_candidato", None)
        datos["espera"] = "cliente"
        try:
            _escribir_estado(estado.get("chat_id"), _id_usuario(usuario),
                             PASO_CAPTURA, datos, conn,
                             estado_id=estado.get("id"))
        except Exception as exc:
            _log(f"no se pudo pedir otro cliente: {exc}")
        return TEXTO_CLIENTE_OTRO

    if espera == "monto":
        cantidad = _cantidad_de_monto(texto)
        if cantidad is None and _afirmativo(norm):
            cantidad = 1
        if cantidad is None:
            datos["espera"] = "monto"
            try:
                _escribir_estado(estado.get("chat_id"), _id_usuario(usuario),
                                 PASO_CAPTURA, datos, conn,
                                 estado_id=estado.get("id"))
            except Exception as exc:
                _log(f"no se pudo repetir la pregunta del monto: {exc}")
            return TEXTO_MONTO
        if cantidad <= 0:
            return TEXTO_MONTO_INVALIDO
        if cantidad > 1:
            return TEXTO_VARIOS.format(cantidad=cantidad)
        datos["vales"] = 1

    elif espera == "cliente":
        cliente, motivo = _cliente(texto, conn)
        if not cliente:
            if motivo == "ambiguo":
                return TEXTO_CLIENTE_AMBIGUO.format(cliente=_texto(texto, MAX_CLIENTE))
            if motivo == "base":
                return TEXTO_CLIENTE
            return TEXTO_SIN_CLIENTE.format(cliente=_texto(texto, MAX_CLIENTE))
        # Se confirma siempre antes de usar el cliente, venga completo o
        # parcial: un vale con el cliente equivocado se cobra a quien no es.
        datos["cliente_candidato"] = cliente
        datos["espera"] = "confirmar_cliente"
        try:
            _escribir_estado(estado.get("chat_id"), _id_usuario(usuario),
                             PASO_CAPTURA, datos, conn,
                             estado_id=estado.get("id"))
        except Exception as exc:
            _log(f"no se pudo pedir la confirmación del cliente: {exc}")
        return TEXTO_CLIENTE_CONFIRMA.format(cliente=cliente["nombre"])

    elif espera == "descripcion":
        descripcion = _texto(texto, MAX_DESCRIPCION)
        if len(descripcion) < DESCRIPCION_MIN:
            return TEXTO_DESCRIPCION_CORTA
        datos["descripcion"] = descripcion

    return _avanzar(estado, usuario, datos, conn)


def _ejecutar(estado, usuario, datos, conn):
    """Confirma y guarda. Solo se llega aquí con un «sí»."""
    ok, info = _crear(usuario, datos, conn)
    if not ok:
        cierre, texto = info
        return _cerrar(estado, cierre, texto, texto, datos, conn)

    datos["vale"] = info["id"]
    datos["folio"] = info["folio"]
    datos["estatus"] = info["estatus"]
    _avisar(usuario, datos)
    texto = _texto_exito(info, datos)
    resultado = f"vale {info['folio']} ({info['estatus']})"
    return _cerrar(estado, PASO_HECHO, resultado, texto, datos, conn)


def en_curso(chat_id, conn=None):
    """True si el chat tiene una solicitud de vale a medias."""
    if conn is None:
        try:
            import config_db
            if not str((config_db.load_db_config() or {}).get("password") or "").strip():
                return False
        except Exception:
            return False
    try:
        return bool(_leer_estado(chat_id, conn))
    except Exception:
        return False


def cancelar(chat_id, conn=None):
    """
    Cierra la acción en curso sin escribir en Field.

    Se usa cuando la persona pide otra consulta («busca el manual del PLC») en
    medio del flujo: la acción se cancela y el bot contesta lo nuevo. Devuelve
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
    Devuelve la respuesta de la solicitud, o None si no hay nada que atender.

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

    if not _whatsapp_activo():
        return None

    texto = _texto(datos.get("texto"))
    norm = _normalizar(texto)

    try:
        estado = _leer_estado(chat_id, conn)

        if (estado and _es_cancelar(norm)
                and (estado.get("datos") or {}).get("espera")
                != "confirmar_cliente"):
            return _cerrar(estado, PASO_CANCELADO, "cancelado por la persona",
                           TEXTO_CANCELADO, estado.get("datos") or {}, conn)

        if estado:
            return _continuar(estado, usuario, texto, norm, conn)

        if pide(texto):
            return _iniciar({"chat_id": chat_id}, usuario, texto, conn)
    except Exception as exc:
        _log(f"la solicitud falló y se ignora: {exc}")
        return None

    return None
