"""compras_tracker.py — Worker que rastrea compras online (Amazon, ML, eBay).

Flujo:
  1. Cada 5 min, parsea correos nuevos de Amazon/ML/eBay en HUB_MailboxMensajes
  2. Extrae: plataforma, descripción, fechas, estado
  3. Crea o actualiza registro en HUB_Compras
  4. Notifica por WhatsApp a Alejandro Mata cuando cambia a "entregado"

Estados: pedido → enviado → en_reparto → entregado

Solo procesa compras a partir de diciembre 2026.

Corre como worker cada 300 segundos (5 min).
"""
import os
import sys
import time
import re
import json
import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from worker_heartbeat import heartbeat
import eccsa_db as db

import logging
log = logging.getLogger("compras_tracker")

LOOP_INTERVAL = int(os.environ.get("COMPRAS_TRACKER_SEG", "300"))
MAX_POR_CICLO = int(os.environ.get("COMPRAS_TRACKER_MAX", "50"))

# Alejandro Mata's phone (IdUsuario 3)
ALEJANDRO_PHONE = "528187043546"

# Plataformas y sus remitentes
PLATAFORMAS = {
    "amazon": ["order-update@amazon.com.mx", "shipment-tracking@amazon.com.mx", "auto-confirm@amazon.com.mx"],
    "mercadolibre": ["notificaciones@mercadolibre.com", "no-reply@mercadolibre.com"],
    "ebay": ["ebay@ebay.com", "members@ebay.com"],
}

# Patrones de asunto → estado
PATRONES = {
    "amazon": [
        (r"Pedido:", "pedido"),
        (r"Enviado:", "enviado"),
        (r"En proceso de entrega", "en_reparto"),
        (r"Entregado:", "entregado"),
    ],
    "mercadolibre": [
        (r"Tu compra de", "pedido"),
        (r"Tu paquete est.*en camino", "enviado"),
        (r"Lleg.*tu compra", "entregado"),
    ],
    "ebay": [
        (r"Shipped:", "enviado"),
        (r"Delivered:", "entregado"),
        (r"Order confirmed", "pedido"),
    ],
}

ESTADO_ORDEN = {"pedido": 0, "enviado": 1, "en_reparto": 2, "entregado": 3}


def _detectar_plataforma(remitente):
    """Detecta la plataforma por el remitente del correo."""
    rem = (remitente or "").lower()
    for plat, remitentes in PLATAFORMAS.items():
        for r in remitentes:
            if r.lower() in rem:
                return plat
    return None


_INVISIBLES = ("\u200e", "\u200f", "\u202a", "\u202b", "\u202c", "\u202d", "\u202e", "\ufeff")


def _limpiar_texto(texto):
    t = str(texto or "")
    for ch in _INVISIBLES:
        t = t.replace(ch, "")
    return " ".join(t.split()).strip()


def _clave_descripcion(texto):
    """Clave para comparar descripciones aunque cambien acentos, signos o marcas invisibles."""
    return "".join(ch for ch in _limpiar_texto(texto).casefold() if ch.isalnum())


def _extraer_descripcion(asunto):
    """Extrae la descripción del producto del asunto."""
    if not asunto:
        return "Sin descripción"
    asunto = _limpiar_texto(asunto)
    # Amazon: "Pedido: ANDAQI 12.1 Inch Capacitive Touch Screen Monitor..."
    # MercadoLibre: "Tu compra de ANDAQI 12.1..."
    # eBay: "Shipped: Item name"
    for prefix in ["Pedido:", "Enviado:", "Entregado:", "En proceso de entrega:",
                   "Tu compra de", "Shipped:", "Delivered:", "Order confirmed:"]:
        if prefix in asunto:
            desc = asunto.split(prefix, 1)[-1].strip()
            desc = _limpiar_texto(desc)
            if desc:
                return desc[:255]
    return asunto[:255]


def _detectar_estado(plataforma, asunto):
    """Detecta el estado por el asunto y la plataforma."""
    if not asunto or not plataforma:
        return None
    patrones = PATRONES.get(plataforma, [])
    for patron, estado in patrones:
        if re.search(patron, asunto, re.IGNORECASE):
            return estado
    return None


def _get_o_crear_compra(conn, plataforma, descripcion, fecha, estado, correo_id):
    """Crea o actualiza una compra. Devuelve (compra_id, estado_anterior, cambio)."""
    descripcion = _limpiar_texto(descripcion) or "Sin descripción"
    clave = _clave_descripcion(descripcion)
    cur = conn.cursor(as_dict=True)
    # Comparar con la clave normalizada: los correos traen marcas invisibles
    # (LRM/RLM) y signos que SQL Server guarda distinto; antes cada vuelta
    # insertaba una compra nueva para el mismo pedido.
    cur.execute("""
        SELECT Id, Estado, Descripcion
        FROM HUB_Compras
        WHERE Plataforma = %s AND Activo = 1
        ORDER BY Id DESC
    """, (plataforma,))
    row = None
    for candidato in cur.fetchall() or []:
        if _clave_descripcion(candidato.get("Descripcion")) == clave:
            row = candidato
            break
    if row:
        compra_id = row["Id"]
        estado_anterior = row["Estado"]
        if _limpiar_texto(row.get("Descripcion")) != descripcion:
            cur.execute("UPDATE HUB_Compras SET Descripcion = %s WHERE Id = %s", (descripcion, compra_id))
        # Solo actualizar si el nuevo estado es "mayor" que el actual
        if ESTADO_ORDEN.get(estado, 0) > ESTADO_ORDEN.get(estado_anterior, 0):
            campo_fecha = {
                "pedido": "FechaPedido",
                "enviado": "FechaEnviado",
                "en_reparto": "FechaEnReparto",
                "entregado": "FechaEntregado",
            }.get(estado)
            campo_correo = {
                "pedido": "IdCorreoPedido",
                "enviado": "IdCorreoEnviado",
                "en_reparto": "IdCorreoEnReparto",
                "entregado": "IdCorreoEntregado",
            }.get(estado)
            if campo_fecha and campo_correo:
                cur.execute(
                    f"UPDATE HUB_Compras SET Estado = %s, {campo_fecha} = %s, {campo_correo} = %s WHERE Id = %s",
                    (estado, fecha, correo_id, compra_id)
                )
                conn.commit()
                return compra_id, estado_anterior, True
        conn.commit()
        return compra_id, estado_anterior, False
    else:
        campo_fecha = {
            "pedido": "FechaPedido",
            "enviado": "FechaEnviado",
            "en_reparto": "FechaEnReparto",
            "entregado": "FechaEntregado",
        }.get(estado)
        campo_correo = {
            "pedido": "IdCorreoPedido",
            "enviado": "IdCorreoEnviado",
            "en_reparto": "IdCorreoEnReparto",
            "entregado": "IdCorreoEntregado",
        }.get(estado)
        if campo_fecha and campo_correo:
            cur.execute(
                f"INSERT INTO HUB_Compras (Plataforma, Descripcion, Estado, {campo_fecha}, {campo_correo}) VALUES (%s, %s, %s, %s, %s)",
                (plataforma, descripcion, estado, fecha, correo_id)
            )
            cur.execute("SELECT CAST(SCOPE_IDENTITY() AS INT) AS id")
            nuevo = cur.fetchone()
            conn.commit()
            return (int(nuevo["id"]) if nuevo and nuevo.get("id") is not None else None), None, True
    return None, None, False


def _notificar_whatsapp(compra_id, plataforma, descripcion, estado):
    """Notifica por WhatsApp a Alejandro Mata."""
    try:
        conn = db.get_connection()
        with conn.cursor(as_dict=True) as cur:
            cur.execute("SELECT Telefono FROM HUB_UsuariosWhatsapp WHERE IdUsuario = 3 AND Activo = 1")
            row = cur.fetchone()
            if not row or not row.get("Telefono"):
                log.warning("Alejandro Mata no tiene WhatsApp vinculado")
                return
            telefono = row["Telefono"]
        
        # Normalizar teléfono
        digits = ''.join(c for c in telefono if c.isdigit())
        if len(digits) >= 10:
            telefono = digits[-10:]
            if len(digits) == 12:
                telefono = "52" + telefono
            elif len(digits) == 13:
                telefono = digits  # ya tiene formato completo
        
        import urllib.request, json
        OPENWA_BASE = "http://openwa:2785"
        OPENWA_SESSION = None
        OPENWA_KEY = None
        with conn.cursor(as_dict=True) as cur:
            for clave in ("openwa_base_url", "openwa_session_id", "openwa_api_key"):
                cur.execute("SELECT Valor FROM HUB_Config WHERE Clave = %s", (clave,))
                row = cur.fetchone()
                val = (row.get("Valor") or "").strip() if row else ""
                if clave == "openwa_base_url":
                    OPENWA_BASE = val or OPENWA_BASE
                elif clave == "openwa_session_id":
                    OPENWA_SESSION = val
                elif clave == "openwa_api_key":
                    OPENWA_KEY = val
        
        if not OPENWA_SESSION or not OPENWA_KEY:
            log.warning("OpenWA no configurado")
            return
        
        estado_txt = {
            "pedido": "Pedido confirmado",
            "enviado": "Enviado",
            "en_reparto": "En reparto",
            "entregado": "Entregado",
        }.get(estado, estado)
        
        msg = f"📦 Compra actualizada: {estado_txt}\n\nPlataforma: {plataforma.capitalize()}\nProducto: {descripcion[:100]}\nEstado: {estado_txt}"
        if estado == "entregado":
            msg += "\n\n✅ El paquete ya llegó."
        
        url = f"{OPENWA_BASE}/api/sessions/{OPENWA_SESSION}/messages/send-text"
        data = json.dumps({"chatId": telefono + "@c.us", "text": msg}).encode()
        req = urllib.request.Request(url, data=data, headers={
            "Content-Type": "application/json",
            "X-API-Key": OPENWA_KEY
        })
        with urllib.request.urlopen(req, timeout=15) as resp:
            log.info("Notificado por WhatsApp a Alejandro Mata: %s", estado)
    except Exception as e:
        log.warning("Error notificando: %s", e)


def _parsear_correos(conn):
    """Parsea correos nuevos de Amazon/ML/eBay y crea/actualiza compras."""
    cur = conn.cursor(as_dict=True)
    # Solo correos de este mes en adelante
    cur.execute("""
        SELECT Id, RemitenteEmail, Asunto, FechaCorreo
        FROM HUB_MailboxMensajes
        WHERE FechaCorreo >= '2026-12-01'
        AND (RemitenteEmail LIKE '%amazon%' OR RemitenteEmail LIKE '%mercadolibre%' OR RemitenteEmail LIKE '%ebay%')
        ORDER BY FechaCorreo ASC
    """)
    correos = cur.fetchall()
    
    procesados = 0
    for correo in correos:
        plataforma = _detectar_plataforma(correo["RemitenteEmail"])
        if not plataforma:
            continue
        estado = _detectar_estado(plataforma, correo["Asunto"])
        if not estado:
            continue
        descripcion = _extraer_descripcion(correo["Asunto"])
        fecha = correo["FechaCorreo"]
        
        compra_id, estado_anterior, cambio = _get_o_crear_compra(
            conn, plataforma, descripcion, fecha, estado, correo["Id"]
        )
        if cambio and estado == "entregado" and estado_anterior != "entregado":
            _notificar_whatsapp(compra_id, plataforma, descripcion, estado)
            procesados += 1
    
    return procesados


def main():
    log.info("Worker compras_tracker iniciado (ciclo %ds)", LOOP_INTERVAL)
    while True:
        try:
            conn = db.get_connection()
            procesados = _parsear_correos(conn)
            conn.close()
            log.info("Ciclo completado: %d cambios", procesados)
            heartbeat("compras_tracker", detail=f"procesados={procesados}", count=procesados)
        except Exception as e:
            log.exception("Error en ciclo: %s", e)
            heartbeat("compras_tracker", detail=f"error: {e}")
        
        time.sleep(LOOP_INTERVAL)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [compras_tracker] %(message)s")
    main()
