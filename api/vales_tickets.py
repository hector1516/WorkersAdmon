"""Lógica compartida entre vales de gasolina y tickets de OxxoGas.

Un vale y el ticket que se registra al cargar son el MISMO evento capturado
dos veces. Antes cada parte vivía por su lado y no había forma de saber qué
vale cerraba qué ticket, así que se escribían vehículo, cliente y
descripción dos veces.

Este módulo concentra las tres reglas para que las dos rutas de alta
(POST /tickets y el sync offline en routers/sync.py) hagan exactamente lo
mismo. La regla que más importa: el vale NUNCA es obligatorio. A veces el vale
no llega y el combustible se carga manual desde la página de OxxoGas, así
que un ticket sin vale es un registro válido.

Estados del vale:  PENDIENTE -> APROBADO -> GENERADO (tiene QR) -> CERRADO
"Abierto" = APROBADO o GENERADO y sin ticket. Como los vales nunca expiran,
esa lista solo se acota porque se van cerrando.
"""

ESTADOS_ABIERTOS = ("APROBADO", "GENERADO")


def folio_ya_registrado(cur, folio: str, excluir_id=None):
    """Devuelve el ticket que ya usa ese folio, o None.

    El folio es la identidad real de una carga: la misma foto, mismo
    vehículo y casi la misma hora. Sin esta validación el folio 324745780
    quedó dos veces registradas y nada lo impedía.
    """
    if not folio:
        return None
    sql = ("SELECT Id, FolioTicket, IdVehiculo, FechaRegistro, Estacion "
           "FROM HUB_OxxoGasTickets WHERE FolioTicket = %s")
    args = [folio]
    if excluir_id is not None:
        sql += " AND Id <> %s"
        args.append(excluir_id)
    cur.execute(sql, tuple(args))
    return cur.fetchone()


def vales_abiertos(cur, id_vehiculo: int, id_cliente: str = None):
    """Vales sin gastar de un vehículo, del más reciente al más viejo.

    Se usa al registrar un ticket: si hay uno solo se preselecciona y se
    prellena el formulario; si hay varios se listan para que el usuario diga
    cuál gastó. Devuelve también la antigüedad en días para poder resaltar
    los viejos: como los vales nunca expiran, uno de hace meses sigue
    apareciendo como "disponible" y es fácil gastarlo por error.
    """
    sql = """
        SELECT s.Id, s.IdAutomovil, s.FechaSolicitud, s.Estatus, s.Descripcion,
               s.Kilometros, s.MontoUnit, s.Cantidad, s.Placa, s.IdCliente,
               a.MarcaModelo AS Vehiculo, c.Cliente AS Empresa,
               DATEDIFF(DAY, s.FechaSolicitud, GETDATE()) AS DiasAbierto
        FROM HUB_SolicitudVales s
        LEFT JOIN HUB_Automoviles a ON s.IdAutomovil = a.Id
        LEFT JOIN clientes c ON s.IdCliente = c.IdCliente
        WHERE s.IdAutomovil = %s
          AND s.IdTicketCierre IS NULL
          AND s.Estatus IN %s
    """
    args = [id_vehiculo, ESTADOS_ABIERTOS]
    if id_cliente:
        sql += " AND s.IdCliente = %s"
        args.append(id_cliente)
    sql += " ORDER BY s.FechaSolicitud DESC"
    cur.execute(sql, tuple(args))
    return cur.fetchall()


def cerrar_vale(cur, vale_id: int, ticket_id: int) -> bool:
    """Marca el vale como gastado por un ticket. Devuelve False si ya estaba.

    IdTicketCierre es lo que permite aplicar la regla de "solo se borran
    vales sin ticket" con una lectura simple, sin joins.

    Los callers usan cursor as_dict=True, así que se lee por clave y no por
    posición.
    """
    if not vale_id:
        return False
    cur.execute("SELECT IdTicketCierre FROM HUB_SolicitudVales WHERE Id = %s", (vale_id,))
    fila = cur.fetchone()
    if not fila:
        return False
    ya_cerrado = fila["IdTicketCierre"] if isinstance(fila, dict) else fila[0]
    if ya_cerrado is not None:
        return False
    cur.execute("""
        UPDATE HUB_SolicitudVales
        SET IdTicketCierre = %s, FechaCierre = GETDATE(), Estatus = 'CERRADO'
        WHERE Id = %s AND IdTicketCierre IS NULL
    """, (ticket_id, vale_id))
    return cur.rowcount > 0


def reabrir_vale(cur, vale_id: int) -> bool:
    """Deshace el cierre. Para cuando se vincula mal o se borra un ticket.

    Vuelve a GENERADO si tenía QR; si no la tenía, a APROBADO para que el
    worker de Go Vale la vuelva a generar.
    """
    if not vale_id:
        return False
    cur.execute("""
        UPDATE HUB_SolicitudVales
        SET IdTicketCierre = NULL, FechaCierre = NULL,
            Estatus = CASE WHEN (CodigoQR IS NULL OR LTRIM(RTRIM(CodigoQR)) = '')
                           THEN 'APROBADO' ELSE 'GENERADO' END
        WHERE Id = %s AND IdTicketCierre IS NOT NULL
    """, (vale_id,))
    return cur.rowcount > 0


def vale_con_ticket(cur, vale_id: int):
    """Vale con los datos de su ticket de cierre, para pintar la lista."""
    cur.execute("""
        SELECT s.Id, s.IdTicketCierre, s.FechaCierre, s.Estatus,
               t.FolioTicket, t.Estacion, t.FechaRegistro
        FROM HUB_SolicitudVales s
        LEFT JOIN HUB_OxxoGasTickets t ON t.Id = s.IdTicketCierre
        WHERE s.Id = %s
    """, (vale_id,))
    return cur.fetchone()


def registrar_ticket(cur, folio, estacion, imagen, imagen_nombre, id_vehiculo,
                     id_usuario, descripcion="", id_cliente=None,
                     id_solicitud_vale=None):
    """Inserta el ticket con las mismas reglas que `POST /tickets` de Field.

    Este es el camino único de alta: la ruta de la app y el bot de WhatsApp
    (que captura el ticket con una foto) llaman aquí, así que un ticket
    registrado por WhatsApp queda igual que uno capturado en Field: mismas
    reglas, mismas columnas y el vale cerrado por `cerrar_vale`.

    Devuelve `(True, {"id", "folio", "estacion"})` o `(False, "motivo")`.
    **No** hace commit: el llamador es el dueño de la transacción y decide si
    confirma o deshace (y ahí van la bitácora y los avisos).

    Lo que NO valida aquí: que el vale sea del vehículo. Eso lo decide cada
    llamador antes, porque el bot debe poder explicarlo en la conversación.
    """
    folio_val = str(folio or "").strip()
    estacion_val = str(estacion or "").strip()
    desc_val = str(descripcion or "").strip()
    cliente_val = str(id_cliente or "").strip() or None
    try:
        vehiculo_val = int(id_vehiculo)
        usuario_val = int(id_usuario)
    except (TypeError, ValueError):
        return False, "Falta el vehículo o el usuario del ticket."
    try:
        vale_val = int(id_solicitud_vale) if id_solicitud_vale not in (
            None, "", "0", 0) else None
    except (TypeError, ValueError):
        vale_val = None

    if not folio_val:
        return False, "El folio del ticket es obligatorio."
    if not estacion_val:
        return False, "La estación es obligatoria."
    if not imagen:
        return False, "La foto del ticket es obligatoria."

    previo = folio_ya_registrado(cur, folio_val)
    if previo:
        # Igual que la ruta: el folio identifica la carga y no se duplica.
        otros = previo.get("Id") if isinstance(previo, dict) else previo[0]
        return False, (f"El folio {folio_val} ya está registrado "
                       f"(ticket #{otros}). No se puede registrar dos veces.")

    # Heredar cliente y servicio/proyecto del vale enlazado cuando el ticket
    # no los trae: son datos que viven en la solicitud del vale.
    if vale_val:
        cur.execute("SELECT IdCliente, Descripcion FROM HUB_SolicitudVales "
                    "WHERE Id = %s", (vale_val,))
        v = cur.fetchone()
        if v:
            if isinstance(v, dict):
                cliente_vale = (v.get("IdCliente") or "")
                desc_vale = (v.get("Descripcion") or "")
            else:
                cliente_vale, desc_vale = v[0] or "", v[1] or ""
            cliente_vale = str(cliente_vale).strip()
            desc_vale = str(desc_vale).strip()
            if not cliente_val:
                cliente_val = cliente_vale or None
            if not desc_val:
                desc_val = desc_vale

    cur.execute("""
        INSERT INTO HUB_OxxoGasTickets
        (FolioTicket, Estacion, ImagenTicket, ImagenNombre, IdVehiculo, Descripcion,
         IdCliente, IdUsuario, FechaRegistro, IdSolicitudVale)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, GETDATE(), %s);
        SELECT CAST(SCOPE_IDENTITY() AS INT) AS new_id;
    """, (folio_val, estacion_val, imagen, imagen_nombre or "ticket.jpg",
          vehiculo_val, desc_val, cliente_val, usuario_val, vale_val))
    fila = cur.fetchone()
    if not fila:
        return False, "No se pudo leer el ticket recién insertado."
    nuevo_id = fila.get("new_id") if isinstance(fila, dict) else fila[0]

    # El vale nunca es obligatorio, pero si se eligió uno se cierra con él.
    cerrar_vale(cur, vale_val, nuevo_id)
    return True, {"id": int(nuevo_id), "folio": folio_val,
                  "estacion": estacion_val}
