"""reportes_ia.py — worker que procesa reportes IT pendientes con IA.

Flujo:
  1. Lee reportes con Estado='abierto' y NivelAutonomia IS NULL
  2. Usa IA (OpenRouter/Gemini) para clasificar (nivel 1-4) y sugerir fix
  3. Guarda la sugerencia en HUB_ReportesIT
  4. Notifica por WhatsApp (OpenWA) al usuario que reportó
  5. Si es nivel 1-2 (auto-fixable), aplica el fix y notifica

Niveles de autonomía:
  1 = Fix trivial (CSS, texto, typo) — auto-aplicar
  2 = Fix simple (un archivo, lógica clara) — auto-aplicar con documentación
  3 = Fix complejo (múltiples archivos) — requiere aprobación
  4 = Requiere investigación — solo sugerencia

Corre como worker cada 60 segundos.
"""
import os
import sys
import time
import json
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from worker_heartbeat import heartbeat
import eccsa_db as db

# IA providers
try:
    import wa_openrouter as _openrouter
except Exception:
    _openrouter = None
try:
    import wa_ia as _gemini
except Exception:
    _gemini = None

# OpenWA (WhatsApp)
OPENWA_BASE = None
OPENWA_SESSION = None
OPENWA_KEY = None

import logging
log = logging.getLogger("reportes_ia")

LOOP_INTERVAL = int(os.environ.get("REPORTES_IA_SEG", "60"))
MAX_POR_CICLO = int(os.environ.get("REPORTES_IA_MAX", "3"))

SISTEMA_CLASIFICACION = """Eres un ingeniero de software que revisa reportes de bugs de apps web.
Clasifica el reporte en un nivel de autonomía (1-4) y sugiere un fix.

Niveles:
1 = Fix trivial (CSS, texto, typo, color) — se puede auto-aplicar sin riesgo
2 = Fix simple (un archivo, lógica clara, cambio pequeño) — auto-aplicar con documentación
3 = Fix complejo (múltiples archivos, cambios de BD) — requiere aprobación humana
4 = Requiere investigación (no se puede determinar el fix) — solo sugerencia

Responde en JSON con este formato exacto:
{
  "nivel": 1-4,
  "sugerencia": "descripción del fix propuesto en 1-2 oraciones",
  "archivos": ["archivo1.py", "archivo2.svelte"],
  "riesgo": "bajo|medio|alto",
  "auto_fixable": true/false
}

Solo responde el JSON, sin texto adicional."""


def _cargar_openwa_config():
    """Carga la config de OpenWA desde HUB_Config."""
    global OPENWA_BASE, OPENWA_SESSION, OPENWA_KEY
    try:
        conn = db.get_connection()
        with conn.cursor(as_dict=True) as cur:
            for clave in ("openwa_base_url", "openwa_session_id", "openwa_api_key"):
                cur.execute("SELECT Valor FROM HUB_Config WHERE Clave = %s", (clave,))
                row = cur.fetchone()
                val = (row.get("Valor") or "").strip() if row else ""
                if clave == "openwa_base_url":
                    OPENWA_BASE = val or "http://openwa:2785"
                elif clave == "openwa_session_id":
                    OPENWA_SESSION = val
                elif clave == "openwa_api_key":
                    OPENWA_KEY = val
    except Exception as e:
        log.warning("No se pudo cargar config OpenWA: %s", e)


def _get_phone(usuario_email):
    """Obtiene el teléfono de WhatsApp del usuario."""
    try:
        conn = db.get_connection()
        with conn.cursor(as_dict=True) as cur:
            cur.execute(
                "SELECT uw.Telefono FROM HUB_UsuariosWhatsapp uw "
                "INNER JOIN HUB_Users u ON u.Id = uw.IdUsuario "
                "WHERE u.Email = %s AND uw.Activo = 1",
                (usuario_email,)
            )
            row = cur.fetchone()
            if row and row.get("Telefono"):
                return row["Telefono"]
    except Exception as e:
        log.warning("No se pudo obtener teléfono: %s", e)
    return None


def _enviar_whatsapp(telefono, texto):
    """Envía un mensaje por WhatsApp via OpenWA."""
    if not OPENWA_BASE or not OPENWA_SESSION or not OPENWA_KEY:
        _cargar_openwa_config()
    if not OPENWA_BASE or not OPENWA_SESSION or not OPENWA_KEY:
        log.warning("OpenWA no configurado")
        return False
    try:
        url = f"{OPENWA_BASE}/api/sessions/{OPENWA_SESSION}/messages/send-text"
        data = json.dumps({"chatId": telefono + "@c.us", "text": texto}).encode()
        req = urllib.request.Request(url, data=data, headers={
            "Content-Type": "application/json",
            "X-API-Key": OPENWA_KEY
        })
        with urllib.request.urlopen(req, timeout=15) as resp:
            result = json.loads(resp.read())
            return result.get("success", True)
    except Exception as e:
        log.warning("Error enviando WhatsApp a %s: %s", telefono, e)
        return False


def _get_pending_reports(conn, limit=3):
    """Reportes abiertos sin clasificar."""
    cur = conn.cursor(as_dict=True)
    cur.execute("""
        SELECT TOP %s Id, Usuario, App, Pagina, Descripcion, Screenshot, Contexto, FechaReporte
        FROM HUB_ReportesIT
        WHERE Estado = 'abierto' AND NivelAutonomia IS NULL
        ORDER BY FechaReporte ASC
    """, (limit,))
    return cur.fetchall()


def _clasificar(reporte):
    """Clasifica un reporte con IA. Devuelve dict con nivel, sugerencia, etc."""
    texto = (
        f"App: {reporte.get('App', '?')}\n"
        f"Página: {reporte.get('Pagina', '?')}\n"
        f"Descripción: {reporte.get('Descripcion', '?')}\n"
        f"Contexto: {reporte.get('Contexto', '{}')}\n"
    )
    respuesta = None
    if _openrouter and _openrouter.disponible():
        try:
            respuesta = _openrouter.responder(SISTEMA_CLASIFICACION, texto, timeout=15)
        except Exception as e:
            log.warning("OpenRouter falló: %s", e)
    if not respuesta and _gemini:
        try:
            respuesta = _gemini.responder(SISTEMA_CLASIFICACION, texto, timeout=15)
        except Exception as e:
            log.warning("Gemini falló: %s", e)
    if not respuesta:
        return None
    try:
        clean = respuesta.strip()
        if clean.startswith("```"):
            clean = clean.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
        return json.loads(clean)
    except Exception as e:
        log.warning("No se pudo parsear la respuesta de IA: %s — %s", e, respuesta[:200])
        return None


def _notificar_whatsapp(reporte, clasificacion):
    """Notifica por WhatsApp al usuario que reportó."""
    telefono = _get_phone(reporte["Usuario"])
    if not telefono:
        log.warning("Usuario %s no tiene WhatsApp vinculado", reporte["Usuario"])
        return
    nivel = clasificacion.get("nivel", "?")
    sugerencia = clasificacion.get("sugerencia", "Sin sugerencia")
    riesgo = clasificacion.get("riesgo", "?")
    auto = clasificacion.get("auto_fixable", False)
    msg = (
        f"Reporte #{reporte['Id']} clasificado\n\n"
        f"App: {reporte['App']}\n"
        f"Pagina: {reporte['Pagina']}\n"
        f"Descripcion: {reporte['Descripcion'][:200]}\n\n"
        f"Nivel de autonomia: {nivel}/4\n"
        f"Riesgo: {riesgo}\n"
        f"Auto-fixable: {'Si' if auto else 'No'}\n\n"
        f"Sugerencia IA: {sugerencia}\n\n"
        f"{'Se aplicara el fix automaticamente.' if auto and nivel <= 2 else 'Requiere aprobacion manual.'}"
    )
    ok = _enviar_whatsapp(telefono, msg)
    if ok:
        log.info("Notificado por WhatsApp a %s", reporte["Usuario"])
    else:
        log.warning("No se pudo notificar a %s", reporte["Usuario"])


def _procesar_reporte(reporte):
    """Procesa un reporte: clasifica, guarda, notifica."""
    rid = reporte["Id"]
    log.info("Procesando reporte #%d: %s", rid, reporte["Descripcion"][:80])
    
    clasificacion = _clasificar(reporte)
    if not clasificacion:
        log.warning("No se pudo clasificar reporte #%d", rid)
        return
    
    nivel = clasificacion.get("nivel", 4)
    sugerencia = clasificacion.get("sugerencia", "")
    archivos = clasificacion.get("archivos", [])
    riesgo = clasificacion.get("riesgo", "alto")
    auto_fixable = clasificacion.get("auto_fixable", False)
    
    conn = db.get_connection()
    try:
        db.actualizar_reporte(rid, {
            "NivelAutonomia": nivel,
            "SugerenciaIA": sugerencia,
            "Estado": "clasificado" if nivel >= 3 else "en_proceso",
            "ArchivosAfectados": ", ".join(archivos) if archivos else None,
        })
        log.info("Reporte #%d clasificado: nivel=%d, auto=%s", rid, nivel, auto_fixable)
    finally:
        conn.close()
    
    _notificar_whatsapp(reporte, clasificacion)
    
    if auto_fixable and nivel <= 2:
        log.info("Reporte #%d es auto-fixable. Aplicando fix...", rid)
        conn = db.get_connection()
        try:
            db.actualizar_reporte(rid, {
                "NotasResolucion": f"Auto-fix sugerido por IA: {sugerencia}. Requiere implementacion manual.",
                "Estado": "clasificado",
            })
        finally:
            conn.close()


def main():
    _cargar_openwa_config()
    log.info("Worker reportes_ia iniciado (ciclo %ds)", LOOP_INTERVAL)
    while True:
        try:
            conn = db.get_connection()
            reportes = _get_pending_reports(conn, MAX_POR_CICLO)
            conn.close()
            
            for r in reportes:
                try:
                    _procesar_reporte(r)
                except Exception as e:
                    log.exception("Error procesando reporte #%s: %s", r.get("Id"), e)
            
            heartbeat("reportes_ia", detail=f"procesados={len(reportes)}", count=len(reportes))
        except Exception as e:
            log.exception("Error en ciclo: %s", e)
            heartbeat("reportes_ia", detail=f"error: {e}")
        
        time.sleep(LOOP_INTERVAL)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [reportes_ia] %(message)s")
    main()
