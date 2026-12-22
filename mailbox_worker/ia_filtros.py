"""
mailbox_worker/ia_filtros.py — filtros que aprenden con IA y reglas.

Embudo por capa (se detiene en la primera que decide):
  1. Permitidos (HUB_MailboxPermitidos) + reglas/bloqueos (los aplica filtros.py)
  2. Bulk determinista por cabeceras -> Spam (cuentas configuradas)
  3. Reputación (HUB_MailboxReputacion) -> Spam o no tocar, sin IA
  4. Zona gris -> IA (Gemini de HUB_AIConfig) en lote, con presupuesto diario
  5. Destilación: cada dominio/remitente con N veredictos spam se convierte en
     regla determinista (HUB_MailboxReglas Origen='ia', IdCuenta=cuenta) y deja
     de gastar IA.

Cualquier fallo (tablas sin migrar, API caída, cuota) deja el correo como
estaba: nunca tumba el sync y nunca borra nada.
"""
import json
import math
import re
from collections import Counter, defaultdict

from .db import ejecuta, filas, una
from . import filtros
from .triaje import remitente_masivo

# Carpetas que nunca se tocan ni cuentan como "correo nuevo para avisar".
CARPETAS_SPAM = ("spam", "junk", "junk e-mail", "junk email", "correo no deseado",
                 "no deseado", "desechados", "trash", "papelera", "eliminados")
CARPETAS_SPAM_SQL = ("'spam','junk','junk e-mail','junk email','correo no deseado',"
                     "'no deseado','desechados','trash','papelera','eliminados'")

# Vocabulario exacto que entiende el motor de reglas del worker.
CAMPOS_REGLA = ("DOMINIO", "FROM", "SUBJECT")
OPERADORES_REGLA = ("CONTIENE", "IGUAL", "EMPIEZA", "TERMINA")
CATEGORIAS_IA = ("spam", "marketing", "legitimo", "importante")
ACCIONES_IA = ("SPAM", "ARCHIVAR", "ETIQUETAR", "NO_HACER", "REVISAR")
UMBRAL_LOCAL = 0.90


# ═══════════════════════════════════════════════════════════════════════════════
# Configuración (HUB_Config)
# ═══════════════════════════════════════════════════════════════════════════════

_IA_CONFIG_KEYS = (
    "mailbox_ia_activa", "mailbox_ia_cuentas", "mailbox_ia_modelo",
    "mailbox_ia_lote", "mailbox_ia_max_llamadas_dia", "mailbox_ia_max_msgs_dia",
    "mailbox_ia_umbral_auto", "mailbox_ia_umbral_regla", "mailbox_ia_auto_aplicar",
    "mailbox_bulk_auto_spam", "mailbox_bulk_auto_cuentas",
    "mailbox_permitidos_activo", "mailbox_local_activo", "mailbox_local_min_muestras",
)


def _cfg(clave, defecto=""):
    try:
        f = una("SELECT TOP 1 Valor FROM HUB_Config WHERE Clave = %s", (clave,))
        valor = (f or {}).get("Valor")
        return valor if valor not in (None, "") else defecto
    except Exception:
        return defecto


def _cfg_bool(clave, defecto=False):
    v = str(_cfg(clave, "1" if defecto else "0")).strip().lower()
    return v in ("1", "true", "si", "sí", "on")


def _cfg_int(clave, defecto=0):
    try:
        return int(str(_cfg(clave, str(defecto))).strip())
    except Exception:
        return defecto


def _cfg_float(clave, defecto=0.0):
    try:
        return float(str(_cfg(clave, str(defecto))).strip())
    except Exception:
        return defecto


def _csv_ints(texto):
    out = set()
    for parte in str(texto or "").replace(";", ",").split(","):
        parte = parte.strip()
        if parte.isdigit():
            out.add(int(parte))
    return out


def _cuentas_configuradas(clave, defecto="2"):
    return _csv_ints(_cfg(clave, defecto))


# ═══════════════════════════════════════════════════════════════════════════════
# Permitidos (allowlist)
# ═══════════════════════════════════════════════════════════════════════════════

def permitidos_activos(id_cuenta):
    """Filas activas que aplican a la cuenta (globales IdCuenta=0 o propias)."""
    try:
        return filas(
            "SELECT Id, IdCuenta, Tipo, Valor FROM HUB_MailboxPermitidos "
            "WHERE Activo = 1 AND (IdCuenta = 0 OR IdCuenta = %s)",
            (int(id_cuenta),),
        )
    except Exception:
        return []


def es_permitido(email, permitidos):
    e = (email or "").strip().lower()
    if not e:
        return False
    dom = e.split("@")[-1] if "@" in e else ""
    for p in permitidos or ():
        tipo = (p.get("Tipo") or "").strip().lower()
        valor = (p.get("Valor") or "").strip().lower().lstrip("@")
        if not valor:
            continue
        if tipo == "email" and e == valor:
            return True
        if tipo == "dominio" and (dom == valor or dom.endswith("." + valor)):
            return True
    return False


def marcar_permitido(id_cuenta, email, motivo="", quien="", alcance="dominio"):
    """Agrega/activa un permitido y lo refleja en reputación."""
    e = (email or "").strip().lower()
    if not e:
        return False, None, None
    dom = e.split("@")[-1] if "@" in e else e
    tipo = "dominio" if (alcance == "dominio" or "@" not in e) else "email"
    valor = dom if tipo == "dominio" else e
    try:
        ejecuta(
            "IF NOT EXISTS (SELECT 1 FROM HUB_MailboxPermitidos "
            "WHERE IdCuenta = %s AND Tipo = %s AND Valor = %s) "
            "INSERT INTO HUB_MailboxPermitidos (IdCuenta, Tipo, Valor, Motivo, CreadoPor) "
            "VALUES (%s, %s, %s, %s, %s)",
            (int(id_cuenta), tipo, valor, int(id_cuenta), tipo, valor,
             (motivo or "")[:200], (quien or "")[:200]),
        )
        ejecuta("UPDATE HUB_MailboxPermitidos SET Activo = 1 "
                "WHERE IdCuenta = %s AND Tipo = %s AND Valor = %s",
                (int(id_cuenta), tipo, valor))
    except Exception:
        return False, tipo, valor
    return True, tipo, valor


# ═══════════════════════════════════════════════════════════════════════════════
# Reputación
# ═══════════════════════════════════════════════════════════════════════════════

_CAMPOS_REP = ("Visto", "Spam", "Marketing", "Legitimo", "Importante", "VecesIA", "VecesHumano")


def _reputacion(id_cuenta, tipo, valor):
    try:
        return una(
            "SELECT * FROM HUB_MailboxReputacion "
            "WHERE IdCuenta = %s AND Tipo = %s AND Valor = %s",
            (int(id_cuenta), tipo, valor),
        )
    except Exception:
        return None


def _reputacion_upsert(id_cuenta, email, campo, n=1):
    if campo not in _CAMPOS_REP:
        return
    e = (email or "").strip().lower()
    if not e:
        return
    pares = [("email", e)]
    if "@" in e:
        pares.append(("dominio", e.split("@")[-1]))
    for tipo, valor in pares:
        try:
            ejecuta(
                "IF NOT EXISTS (SELECT 1 FROM HUB_MailboxReputacion "
                "WHERE IdCuenta = %s AND Tipo = %s AND Valor = %s) "
                "INSERT INTO HUB_MailboxReputacion (IdCuenta, Tipo, Valor) "
                "VALUES (%s, %s, %s)",
                (int(id_cuenta), tipo, valor, int(id_cuenta), tipo, valor),
            )
            ejecuta(
                f"UPDATE HUB_MailboxReputacion SET {campo} = {campo} + %s, "
                "Actualizado = GETDATE() WHERE IdCuenta = %s AND Tipo = %s AND Valor = %s",
                (int(n), int(id_cuenta), tipo, valor),
            )
        except Exception:
            pass


def sumar_reputacion(id_cuenta, email, campo, n=1, categoria=None, accion=None,
                     confianza=None, por_ia=False, por_humano=False, permitido=None):
    _reputacion_upsert(id_cuenta, email, campo, n)
    e = (email or "").strip().lower()
    if not e:
        return
    if categoria:
        try:
            ejecuta(
                "UPDATE HUB_MailboxReputacion SET UltimaCategoria = %s, Actualizado = GETDATE() "
                "WHERE IdCuenta = %s AND Tipo = 'email' AND Valor = %s",
                ((categoria or "")[:20], int(id_cuenta), e),
            )
        except Exception:
            pass
    if accion:
        try:
            ejecuta(
                "UPDATE HUB_MailboxReputacion SET UltimaAccion = %s, Actualizado = GETDATE() "
                "WHERE IdCuenta = %s AND Tipo = 'email' AND Valor = %s",
                ((accion or "")[:16], int(id_cuenta), e),
            )
        except Exception:
            pass
    if confianza is not None:
        try:
            ejecuta(
                "UPDATE HUB_MailboxReputacion SET UltimaConfianza = %s, Actualizado = GETDATE() "
                "WHERE IdCuenta = %s AND Tipo = 'email' AND Valor = %s",
                (float(confianza), int(id_cuenta), e),
            )
        except Exception:
            pass
    if por_ia:
        _reputacion_upsert(id_cuenta, email, "VecesIA", 1)
    if por_humano:
        _reputacion_upsert(id_cuenta, email, "VecesHumano", 1)
    if permitido is not None:
        try:
            ejecuta(
                "UPDATE HUB_MailboxReputacion SET Permitido = %s, Actualizado = GETDATE() "
                "WHERE IdCuenta = %s AND (Valor = %s OR Valor = %s)",
                (1 if permitido else 0, int(id_cuenta), e,
                 e.split("@")[-1] if "@" in e else e),
            )
        except Exception:
            pass


# ═══════════════════════════════════════════════════════════════════════════════
# Credenciales / presupuesto de IA
# ═══════════════════════════════════════════════════════════════════════════════

def _ia_credenciales():
    try:
        f = una("SELECT TOP 1 ApiKey, Model FROM HUB_AIConfig ORDER BY Id ASC")
        if f and f.get("ApiKey"):
            return str(f.get("ApiKey")).strip(), (f.get("Model") or "").strip()
    except Exception:
        pass
    return "", ""


def _modelo_ia():
    modelo = (_cfg("mailbox_ia_modelo", "") or "").strip()
    if not modelo:
        _, modelo = _ia_credenciales()
    modelo = modelo or "gemini-3.5-flash-lite"
    # Regla conocida del repo: gemini-2.0/2.5-flash responden 404.
    if modelo in ("gemini-2.0-flash", "gemini-2.5-flash"):
        modelo = "gemini-3.5-flash-lite"
    return modelo


def _presupuesto(id_cuenta):
    """Devuelve (llamadas_restantes, mensajes_restantes)."""
    max_llamadas = _cfg_int("mailbox_ia_max_llamadas_dia", 40)
    max_msgs = _cfg_int("mailbox_ia_max_msgs_dia", 200)
    usadas, msgs = 0, 0
    try:
        f = una(
            "SELECT Llamadas, Mensajes FROM HUB_MailboxIaUso "
            "WHERE IdCuenta = %s AND Fecha = CONVERT(date, GETDATE())",
            (int(id_cuenta),),
        )
        if f:
            usadas = int(f.get("Llamadas") or 0)
            msgs = int(f.get("Mensajes") or 0)
    except Exception:
        pass
    return max(0, max_llamadas - usadas), max(0, max_msgs - msgs)


def _registrar_uso(id_cuenta, llamadas, mensajes, tin, tout):
    try:
        ejecuta(
            "IF EXISTS (SELECT 1 FROM HUB_MailboxIaUso WHERE IdCuenta = %s "
            "AND Fecha = CONVERT(date, GETDATE())) "
            "UPDATE HUB_MailboxIaUso SET Llamadas = Llamadas + %s, Mensajes = Mensajes + %s, "
            " TokensIn = TokensIn + %s, TokensOut = TokensOut + %s "
            "WHERE IdCuenta = %s AND Fecha = CONVERT(date, GETDATE()) "
            "ELSE "
            "INSERT INTO HUB_MailboxIaUso (IdCuenta, Fecha, Llamadas, Mensajes, TokensIn, TokensOut) "
            "VALUES (%s, CONVERT(date, GETDATE()), %s, %s, %s, %s)",
            (int(id_cuenta), int(llamadas), int(mensajes), int(tin), int(tout), int(id_cuenta),
             int(id_cuenta), int(llamadas), int(mensajes), int(tin), int(tout)),
        )
    except Exception:
        pass


# ═══════════════════════════════════════════════════════════════════════════════
# IA (Gemini en lote)
# ═══════════════════════════════════════════════════════════════════════════════

_PROMPT = """Eres un filtro de spam corporativo. Recibes un lote de correos en JSON y
devuelves SOLO un array JSON, sin explicaciones ni markdown, con un objeto por id:
{"id": <id>, "categoria": "spam"|"marketing"|"legitimo"|"importante",
 "accion": "SPAM"|"ARCHIVAR"|"ETIQUETAR"|"NO_HACER"|"REVISAR",
 "etiqueta": ""|"texto", "confianza": 0.0-1.0,
 "regla_sugerida": {"campo":"DOMINIO"|"FROM"|"SUBJECT", "operador":"CONTIENE"|"IGUAL"|"EMPIEZA"|"TERMINA", "valor":"..."},
 "motivo": "max 160 caracteres"}

Criterios: "spam" es estafa/phishing/acoso o publicidad no deseada; "marketing"
boletines/promociones de marcas; "legitimo" correo humano o transaccional util
(facturas, codigos de seguridad, clientes, proveedores); "importante" requiere accion
humana. Nunca uses ELIMINAR. Si dudas, usa accion REVISAR y confianza baja.
Para regla_sugerida usa DOMINIO con el dominio del remitente cuando el remitente sea
claramente no deseado (marketing/spam repetible); si no, dejala vacia/"".

Correos:
"""


def _snippet_msg(msg):
    def t(v, n):
        return re.sub(r"\s+", " ", str(v or "")).strip()[:n]
    return {
        "id": int(msg["Id"]),
        "remitente_email": t(msg.get("RemitenteEmail"), 200),
        "remitente_nombre": t(msg.get("RemitenteNombre"), 120),
        "dominio": (msg.get("RemitenteEmail") or "").split("@")[-1][:120].lower(),
        "asunto": t(msg.get("Asunto"), 200),
        "auth": t(msg.get("AuthResultado"), 10),
        "es_bulk": bool(msg.get("EsBulk")),
        "tiene_lista": bool(msg.get("TieneLista")),
        "auto_submitted": bool(msg.get("AutoSubmitted")),
        "tiene_adjuntos": bool(msg.get("TieneAdjuntos")),
        "extracto": t(msg.get("Extracto"), 240),
    }


def _extraer_json(texto):
    txt = (texto or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```[a-zA-Z]*\s*", "", txt)
        txt = re.sub(r"\s*```$", "", txt)
    try:
        return json.loads(txt)
    except Exception:
        pass
    ini = txt.find("[")
    fin = txt.rfind("]")
    if ini >= 0 and fin > ini:
        try:
            return json.loads(txt[ini:fin + 1])
        except Exception:
            return None
    ini = txt.find("{")
    fin = txt.rfind("}")
    if ini >= 0 and fin > ini:
        try:
            obj = json.loads(txt[ini:fin + 1])
            if isinstance(obj, dict):
                for k in ("resultados", "correos", "items", "results"):
                    if isinstance(obj.get(k), list):
                        return obj[k]
        except Exception:
            return None
    return None


def _llamar_gemini(lote, api_key, modelo):
    """Devuelve (lista, tokens_in, tokens_out). Lanza en fallo de red/API."""
    import google.generativeai as genai  # import perezoso: sin key no se carga
    genai.configure(api_key=api_key)
    model = genai.GenerativeModel(modelo)
    entrada = json.dumps([_snippet_msg(m) for m in lote], ensure_ascii=False)
    resp = model.generate_content(_PROMPT + entrada)
    texto = getattr(resp, "text", "") or ""
    datos = _extraer_json(texto)
    tin, tout = 0, 0
    meta = getattr(resp, "usage_metadata", None)
    if meta is not None:
        tin = int(getattr(meta, "prompt_token_count", 0) or 0)
        tout = int(getattr(meta, "candidates_token_count", 0) or 0)
    return (datos if isinstance(datos, list) else []), tin, tout


def _normalizar_decision(item):
    if not isinstance(item, dict):
        return None
    try:
        mid = int(item.get("id"))
    except Exception:
        return None
    cat = str(item.get("categoria") or "").strip().lower()
    if cat not in CATEGORIAS_IA:
        cat = "spam" if cat in ("basura", "spam ") else "legitimo"
    accion = str(item.get("accion") or "").strip().upper()
    if accion not in ACCIONES_IA:
        accion = "REVISAR"
    try:
        conf = float(item.get("confianza"))
    except Exception:
        conf = 0.0
    conf = max(0.0, min(1.0, conf))
    rs = item.get("regla_sugerida") if isinstance(item.get("regla_sugerida"), dict) else {}
    campo = str(rs.get("campo") or "").strip().upper()
    operador = str(rs.get("operador") or "").strip().upper()
    valor = str(rs.get("valor") or "").strip()[:320]
    if campo not in CAMPOS_REGLA:
        campo, operador, valor = "", "", ""
    if operador not in OPERADORES_REGLA:
        operador = "CONTIENE"
    etiqueta = str(item.get("etiqueta") or "").strip()[:60]
    motivo = str(item.get("motivo") or "").strip()[:300]
    return {
        "id_mensaje": mid, "categoria": cat, "accion": accion,
        "confianza": round(conf, 2), "campo": campo, "operador": operador,
        "valor": valor, "etiqueta": etiqueta, "motivo": motivo,
    }


# ═══════════════════════════════════════════════════════════════════════════════
# Decisiones: guardar y aplicar
# ═══════════════════════════════════════════════════════════════════════════════

def _ya_decidido(id_mensaje):
    try:
        return bool(una("SELECT Id FROM HUB_MailboxIaDecisiones WHERE IdMensaje = %s",
                        (int(id_mensaje),)))
    except Exception:
        return False


def _guardar_decision(id_cuenta, msg, d, modelo, tin, tout, estado, aplicada):
    try:
        return ejecuta(
            "IF NOT EXISTS (SELECT 1 FROM HUB_MailboxIaDecisiones WHERE IdMensaje = %s) "
            "INSERT INTO HUB_MailboxIaDecisiones "
            "(IdMensaje, IdCuenta, RemitenteEmail, Dominio, Modelo, Categoria, Confianza, "
            " AccionSugerida, Etiqueta, ReglaCampo, ReglaOperador, ReglaValor, Motivo, "
            " TokensIn, TokensOut, Estado, Aplicada) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (int(msg["Id"]), int(msg["Id"]), int(id_cuenta), (msg.get("RemitenteEmail") or "")[:320],
             ((msg.get("RemitenteEmail") or "").split("@")[-1] if "@" in (msg.get("RemitenteEmail") or "") else "")[:255],
             (modelo or "")[:60], d["categoria"], d["confianza"], d["accion"],
             (d.get("etiqueta") or "")[:80], d.get("campo") or None, d.get("operador") or None,
             (d.get("valor") or None), (d.get("motivo") or "")[:300],
             int(tin or 0), int(tout or 0), estado, 1 if aplicada else 0),
        )
    except Exception:
        return 0


def _carpeta_spam(cliente):
    return filtros._carpeta_por_nombre(cliente, (
        "spam", "junk", "junk e-mail", "correo no deseado", "no deseado",
        "desechados", "spam/quarantine",
    ))


def _carpeta_archivo(cliente):
    return filtros._carpeta_por_nombre(cliente, (
        "archivados", "archive", "archivo", "archives", "papelera", "trash",
    ))


def _mover_spam(cuenta, cliente, msg, motivo_etiqueta="spam"):
    try:
        destino_spam = _carpeta_spam(cliente)
        regla = {"Id": None, "Accion": "SPAM", "Etiqueta": motivo_etiqueta}
        return bool(filtros.aplicar_accion(cliente, cuenta, msg, regla, "", destino_spam))
    except Exception:
        return False


def _aplicar_decision(cuenta, cliente, msg, d, destino_spam=None):
    """Aplica la acción decidida (nunca ELIMINAR). Devuelve (aplicada, movido_spam)."""
    accion = (d.get("accion") or "").upper()
    if accion == "SPAM":
        ok = _mover_spam(cuenta, cliente, msg, d.get("etiqueta") or "spam")
        return ok, ok
    if accion == "ARCHIVAR":
        try:
            destino = _carpeta_archivo(cliente)
            regla = {"Id": None, "Accion": "ARCHIVAR", "Etiqueta": d.get("etiqueta") or "archivado"}
            ok = bool(filtros.aplicar_accion(cliente, cuenta, msg, regla, destino, ""))
            return ok, False
        except Exception:
            return False, False
    if accion == "ETIQUETAR":
        try:
            etiqueta = d.get("etiqueta") or d.get("categoria") or "ia"
            regla = {"Id": None, "Accion": "ETIQUETAR", "Etiqueta": etiqueta}
            ok = bool(filtros.aplicar_accion(cliente, cuenta, msg, regla, "", ""))
            return ok, False
        except Exception:
            return False, False
    return False, False


def _reflejar_reputacion(id_cuenta, msg, d, aplicada, por_local=False):
    email = msg.get("RemitenteEmail") or ""
    cat = d.get("categoria") or ""
    sumar_reputacion(id_cuenta, email, "Visto", 1, categoria=cat,
                     accion=d.get("accion"), confianza=d.get("confianza"),
                     por_ia=not por_local)
    campo = {"spam": "Spam", "marketing": "Marketing",
             "legitimo": "Legitimo", "importante": "Importante"}.get(cat)
    if campo:
        sumar_reputacion(id_cuenta, email, campo, 1, por_ia=not por_local)
    if aplicada and d.get("accion") in ("SPAM", "ARCHIVAR", "ETIQUETAR"):
        sumar_reputacion(id_cuenta, email, "Spam" if d.get("accion") == "SPAM" else "Marketing", 0)


# ═══════════════════════════════════════════════════════════════════════════════
# Clasificador local opcional (Fase 4): Naive Bayes binario spam vs ham
# ═══════════════════════════════════════════════════════════════════════════════

_TOK_RE = re.compile(r"[a-z0-9]{3,}")


def _tokens(texto):
    return _TOK_RE.findall((texto or "").lower())[:120]


def _entrenar_local(min_muestras=10):
    """Entrena con las decisiones IA/humanas ya guardadas. None si no hay datos."""
    try:
        rows = filas(
            "SELECT d.Categoria AS Categoria, m.Asunto AS Asunto, m.Extracto AS Extracto "
            "FROM HUB_MailboxIaDecisiones d "
            "INNER JOIN HUB_MailboxMensajes m ON m.Id = d.IdMensaje "
            "WHERE d.Categoria IN ('spam','marketing','legitimo','importante')"
        )
    except Exception:
        return None
    if not rows:
        return None
    spam_docs, ham_docs = 0, 0
    tok_spam, tok_ham = Counter(), Counter()
    for r in rows:
        toks = _tokens(f"{r.get('Asunto') or ''} {r.get('Extracto') or ''}")
        if (r.get("Categoria") or "") == "spam":
            spam_docs += 1
            tok_spam.update(toks)
        else:
            ham_docs += 1
            tok_ham.update(toks)
    if spam_docs + ham_docs < min_muestras or spam_docs < 3 or ham_docs < 3:
        return None
    vocab = set(tok_spam) | set(tok_ham)
    return {
        "spam_docs": spam_docs, "ham_docs": ham_docs,
        "tok_spam": tok_spam, "tok_ham": tok_ham,
        "spam_total": sum(tok_spam.values()), "ham_total": sum(tok_ham.values()),
        "vocab": len(vocab),
    }


def _predecir_local(modelo, msg):
    """Devuelve ('spam'|'legitimo', confianza) o None si no hay señal clara."""
    if not modelo:
        return None
    toks = _tokens(f"{msg.get('Asunto') or ''} {msg.get('Extracto') or ''}")
    if not toks:
        return None
    total_docs = modelo["spam_docs"] + modelo["ham_docs"]
    p_spam = math.log((modelo["spam_docs"] + 1) / (total_docs + 2))
    p_ham = math.log((modelo["ham_docs"] + 1) / (total_docs + 2))
    v = max(1, modelo["vocab"])
    hits_spam = 0
    for t in set(toks):
        cs = modelo["tok_spam"].get(t, 0)
        ch = modelo["tok_ham"].get(t, 0)
        if cs + ch == 0:
            continue
        if cs > ch:
            hits_spam += 1
        p_spam += math.log((cs + 1) / (modelo["spam_total"] + v))
        p_ham += math.log((ch + 1) / (modelo["ham_total"] + v))
    m = max(p_spam, p_ham)
    prob_spam = math.exp(p_spam - m) / (math.exp(p_spam - m) + math.exp(p_ham - m))
    if prob_spam >= UMBRAL_LOCAL and hits_spam >= 2:
        return "spam", round(prob_spam, 2)
    return None


# ═══════════════════════════════════════════════════════════════════════════════
# Destilación: reputación -> reglas deterministas
# ═══════════════════════════════════════════════════════════════════════════════

def aprobar_sugerencia(decision_id, quien="", id_usuario=1):
    """Aprueba una decisión PENDIENTE: crea regla y encola el movimiento si SPAM.
    La usa el panel (SSR y API JSON)."""
    d = una("SELECT TOP 1 * FROM HUB_MailboxIaDecisiones WHERE Id = %s",
            (int(decision_id),))
    if not d:
        raise ValueError("Sugerencia no encontrada")
    if (d.get("Estado") or "").upper() != "PENDIENTE":
        raise ValueError("La sugerencia ya fue revisada")
    cid = int(d["IdCuenta"])
    rem = (d.get("RemitenteEmail") or "").strip().lower()
    campo = (d.get("ReglaCampo") or "").strip().upper()
    operador = (d.get("ReglaOperador") or "CONTIENE").strip().upper()
    valor = (d.get("ReglaValor") or "").strip()
    if campo not in CAMPOS_REGLA or not valor:
        if "@" in rem and (d.get("Categoria") in ("spam", "marketing")):
            campo, operador, valor = "DOMINIO", "CONTIENE", rem.split("@")[-1]
        else:
            campo, operador, valor = "FROM", "CONTIENE", rem
    if operador not in OPERADORES_REGLA:
        operador = "CONTIENE"
    accion = (d.get("AccionSugerida") or "SPAM").strip().upper()
    if accion not in ACCIONES_IA or accion == "ELIMINAR":
        accion = "SPAM"
    etiqueta = (d.get("Etiqueta") or ("Spam" if accion == "SPAM" else d.get("Categoria") or "ia"))[:60]
    regla_creada = False
    if valor:
        try:
            n = ejecuta(
                "IF NOT EXISTS (SELECT 1 FROM HUB_MailboxReglas WHERE IdCuenta = %s "
                "AND Campo = %s AND Operador = %s AND Valor = %s AND Accion = %s AND Activa = 1) "
                "INSERT INTO HUB_MailboxReglas (IdUsuario, Prioridad, Campo, Operador, Valor, "
                " Accion, Etiqueta, Activa, Creado, Origen, IdCuenta) "
                "VALUES (%s, 10, %s, %s, %s, %s, %s, 1, GETDATE(), 'ia', %s)",
                (cid, campo, operador, valor, accion, int(id_usuario or 1), campo,
                 operador, valor, accion, etiqueta, cid),
            )
            regla_creada = bool(n and n > 0)
        except Exception:
            pass
    try:
        if accion == "SPAM":
            ejecuta(
                "INSERT INTO HUB_MailboxColaOperaciones "
                "(IdCuenta, IdUsuario, IdMensaje, Operacion, Valor, Estado, Creado) "
                "VALUES (%s, %s, %s, 'move', %s, 'PENDIENTE', GETDATE())",
                (cid, int(id_usuario or 1), d["IdMensaje"], "Spam"),
            )
        elif accion == "ETIQUETAR":
            ejecuta("UPDATE HUB_MailboxMensajes SET Etiqueta = %s WHERE Id = %s",
                    (etiqueta, d["IdMensaje"]))
    except Exception:
        pass
    ejecuta(
        "UPDATE HUB_MailboxIaDecisiones SET Estado = 'APROBADA', Aplicada = 1, "
        "RevisadoPor = %s, Revisado = GETDATE() WHERE Id = %s",
        ((quien or "")[:200], int(decision_id)),
    )
    cat = (d.get("Categoria") or "").lower()
    sumar_reputacion(cid, rem,
                     "Spam" if cat == "spam" else ("Marketing" if cat == "marketing" else "Legitimo"),
                     1, por_humano=True)
    return {"ok": True, "regla_creada": regla_creada, "accion": accion,
            "campo": campo, "valor": valor}


def rechazar_sugerencia(decision_id, quien=""):
    """Rechaza una sugerencia: la marca RECHAZADA y permite el dominio."""
    d = una("SELECT TOP 1 * FROM HUB_MailboxIaDecisiones WHERE Id = %s",
            (int(decision_id),))
    if not d:
        raise ValueError("Sugerencia no encontrada")
    if (d.get("Estado") or "").upper() != "PENDIENTE":
        raise ValueError("La sugerencia ya fue revisada")
    ejecuta(
        "UPDATE HUB_MailboxIaDecisiones SET Estado = 'RECHAZADA', RevisadoPor = %s, "
        "Revisado = GETDATE() WHERE Id = %s",
        ((quien or "")[:200], int(decision_id)),
    )
    marcar_permitido(int(d["IdCuenta"]), d.get("RemitenteEmail") or "", alcance="dominio",
                     motivo=f"sugerencia IA #{decision_id} rechazada", quien=quien)
    return {"ok": True}


def metricas_panel():
    """Resumen para el panel (SSR/JSON): uso, decisiones, reglas IA y permitidos."""
    out = {"uso": {"llamadas_hoy": 0, "mensajes_hoy": 0, "tokens_in_hoy": 0,
                   "tokens_out_hoy": 0},
           "decisiones": {"total": 0, "aplicadas": 0, "pendientes": 0, "spam_ia": 0},
           "reglas_ia": 0, "permitidos": 0, "remitentes_aprendidos": 0}
    try:
        f = una(
            "SELECT SUM(Llamadas) AS L, SUM(Mensajes) AS M, SUM(TokensIn) AS Ti, "
            "       SUM(TokensOut) AS To FROM HUB_MailboxIaUso "
            "WHERE Fecha = CONVERT(date, GETDATE())")
        if f:
            out["uso"] = {"llamadas_hoy": int(f.get("L") or 0),
                          "mensajes_hoy": int(f.get("M") or 0),
                          "tokens_in_hoy": int(f.get("Ti") or 0),
                          "tokens_out_hoy": int(f.get("To") or 0)}
    except Exception:
        pass
    try:
        f = una(
            "SELECT COUNT(*) AS total, "
            " ISNULL(SUM(CASE WHEN Aplicada = 1 THEN 1 ELSE 0 END),0) AS aplicadas, "
            " ISNULL(SUM(CASE WHEN Estado = 'PENDIENTE' THEN 1 ELSE 0 END),0) AS pendientes, "
            " ISNULL(SUM(CASE WHEN Categoria = 'spam' THEN 1 ELSE 0 END),0) AS spam_ia "
            "FROM HUB_MailboxIaDecisiones")
        if f:
            out["decisiones"] = {"total": int(f.get("total") or 0),
                                 "aplicadas": int(f.get("aplicadas") or 0),
                                 "pendientes": int(f.get("pendientes") or 0),
                                 "spam_ia": int(f.get("spam_ia") or 0)}
    except Exception:
        pass
    for clave, sql in (
        ("reglas_ia", "SELECT COUNT(*) AS n FROM HUB_MailboxReglas WHERE Origen = 'ia' AND Activa = 1"),
        ("permitidos", "SELECT COUNT(*) AS n FROM HUB_MailboxPermitidos WHERE Activo = 1"),
        ("remitentes_aprendidos", "SELECT COUNT(*) AS n FROM HUB_MailboxReputacion WHERE ReglaCreada = 1"),
    ):
        try:
            out[clave] = int((una(sql) or {}).get("n") or 0)
        except Exception:
            pass
    return out


def listar_sugerencias(estado="PENDIENTE", limite=100):
    estado = (estado or "PENDIENTE").upper()
    try:
        return filas(
            "SELECT TOP (%s) d.Id, d.IdMensaje, d.IdCuenta, d.RemitenteEmail, d.Dominio, "
            " d.Categoria, d.Confianza, d.AccionSugerida, d.Etiqueta, d.ReglaCampo, "
            " d.ReglaOperador, d.ReglaValor, d.Motivo, d.Creado, m.Asunto, c.Email AS CuentaEmail "
            "FROM HUB_MailboxIaDecisiones d "
            "LEFT JOIN HUB_MailboxMensajes m ON m.Id = d.IdMensaje "
            "LEFT JOIN HUB_MailboxCuentas c ON c.Id = d.IdCuenta "
            "WHERE d.Estado = %s ORDER BY d.Creado DESC, d.Id DESC",
            (int(limite), estado),
        )
    except Exception:
        return []


def listar_permitidos():
    try:
        return filas(
            "SELECT Id, IdCuenta, Tipo, Valor, Motivo, CreadoPor, Creado "
            "FROM HUB_MailboxPermitidos WHERE Activo = 1 ORDER BY Creado DESC")
    except Exception:
        return []


def quitar_permitido(permitido_id):
    ejecuta("UPDATE HUB_MailboxPermitidos SET Activo = 0 WHERE Id = %s",
            (int(permitido_id),))


def _primero_usuario_cuenta(id_cuenta):
    try:
        f = una("SELECT TOP 1 IdUsuario FROM HUB_MailboxCuentasLinks "
                "WHERE IdCuenta = %s ORDER BY IdUsuario", (int(id_cuenta),))
        if f and f.get("IdUsuario"):
            return int(f["IdUsuario"])
    except Exception:
        pass
    return 1


def destilar_reglas(id_cuenta, umbral=None):
    """Crea reglas SPAM para remitentes/dominios con Spam >= umbral. Devuelve n."""
    if umbral is None:
        umbral = _cfg_int("mailbox_ia_umbral_regla", 2)
    if umbral < 1:
        umbral = 1
    try:
        filas_rep = filas(
            "SELECT Tipo, Valor, Spam FROM HUB_MailboxReputacion "
            "WHERE IdCuenta = %s AND Spam >= %s AND ReglaCreada = 0",
            (int(id_cuenta), int(umbral)),
        )
    except Exception:
        return 0
    if not filas_rep:
        return 0
    dominios = {r["Valor"] for r in filas_rep if r.get("Tipo") == "dominio"}
    usuario = _primero_usuario_cuenta(id_cuenta)
    creadas = 0
    for r in filas_rep:
        tipo = r.get("Tipo")
        valor = (r.get("Valor") or "").strip()
        if not valor:
            continue
        if tipo == "email" and "@" in valor and valor.split("@")[-1] in dominios:
            # Ya hay (o habrá) regla de dominio: no duplicar.
            try:
                ejecuta("UPDATE HUB_MailboxReputacion SET ReglaCreada = 1 "
                        "WHERE IdCuenta = %s AND Tipo = %s AND Valor = %s",
                        (int(id_cuenta), tipo, valor))
            except Exception:
                pass
            continue
        campo = "DOMINIO" if tipo == "dominio" else "FROM"
        try:
            n = ejecuta(
                "IF NOT EXISTS (SELECT 1 FROM HUB_MailboxReglas WHERE IdCuenta = %s "
                "AND Campo = %s AND Operador = 'CONTIENE' AND Valor = %s "
                "AND Accion = 'SPAM' AND Activa = 1) "
                "INSERT INTO HUB_MailboxReglas "
                "(IdUsuario, Prioridad, Campo, Operador, Valor, Accion, Etiqueta, Activa, Origen, IdCuenta) "
                "VALUES (%s, 10, %s, 'CONTIENE', %s, 'SPAM', 'Spam', 1, 'ia', %s)",
                (int(id_cuenta), campo, valor, usuario, campo, valor, int(id_cuenta)),
            )
            if n and n > 0:
                creadas += 1
            ejecuta("UPDATE HUB_MailboxReputacion SET ReglaCreada = 1 "
                    "WHERE IdCuenta = %s AND Tipo = %s AND Valor = %s",
                    (int(id_cuenta), tipo, valor))
        except Exception:
            continue
    return creadas


# ═══════════════════════════════════════════════════════════════════════════════
# Proceso principal (llamado desde sync.py)
# ═══════════════════════════════════════════════════════════════════════════════

_COLS_MSG = ("Id, IdCuenta, UID, Carpeta, RemitenteNombre, RemitenteEmail, ParaTexto, "
             "CcTexto, Asunto, Extracto, MessageId, Etiqueta, Visto, Eliminado, "
             "EsBulk, AutoSubmitted, TieneLista, AuthResultado, InReplyTo, TieneAdjuntos")


def _cargar_mensajes(ids, id_cuenta):
    out = []
    ids = [int(i) for i in ids]
    for i in range(0, len(ids), 200):
        lote = ids[i:i + 200]
        marcas = ",".join(["%s"] * len(lote))
        try:
            out.extend(filas(
                f"SELECT {_COLS_MSG} FROM HUB_MailboxMensajes "
                f"WHERE IdCuenta = %s AND Id IN ({marcas})",
                tuple([int(id_cuenta)] + lote),
            ))
        except Exception:
            continue
    return out


def _es_carpeta_spam(carpeta):
    c = (carpeta or "").strip().lower()
    if not c:
        return False
    return any(c == x or c.startswith(x + "/") or x in c for x in CARPETAS_SPAM)


def _es_bulk(msg):
    if msg.get("EsBulk") or msg.get("TieneLista") or msg.get("AutoSubmitted"):
        return True
    if (msg.get("AuthResultado") or "").strip().lower() == "fail":
        return True
    return bool(remitente_masivo(msg.get("RemitenteEmail"), msg.get("RemitenteNombre")))


def procesar(cuenta, cliente, nuevos_ids=None, excluir=None):
    """
    Aplica el embudo a los mensajes NUEVOS de la cuenta y destila reglas.
    Devuelve un resumen dict. Nunca lanza hacia arriba.
    """
    resumen = {"bulk_movidos": 0, "spam_movidos": 0, "ia_llamadas": 0,
               "ia_mensajes": 0, "local_clasificados": 0, "reglas_creadas": 0,
               "permitidos": 0, "procesados": 0, "decisiones": 0}
    try:
        cid = int(cuenta["Id"])
    except Exception:
        return resumen
    try:
        permitidos = permitidos_activos(cid)
        umbral = max(1, _cfg_int("mailbox_ia_umbral_regla", 2))
        auto_aplicar = _cfg_bool("mailbox_ia_auto_aplicar", False)
        umbral_auto = _cfg_float("mailbox_ia_umbral_auto", 0.85)
        bulk_activo = _cfg_bool("mailbox_bulk_auto_spam", False) and \
            cid in _cuentas_configuradas("mailbox_bulk_auto_cuentas", "2")
        ia_activa = _cfg_bool("mailbox_ia_activa", False) and \
            cid in _cuentas_configuradas("mailbox_ia_cuentas", "2")
        local_activo = _cfg_bool("mailbox_local_activo", False)

        ids = [int(i) for i in (nuevos_ids or [])]
        excl = {int(i) for i in (excluir or set())}
        ids = [i for i in ids if i not in excl]

        candidatos = []   # zona gris para IA / local
        if ids:
            for msg in _cargar_mensajes(ids, cid):
                resumen["procesados"] += 1
                if msg.get("Eliminado"):
                    continue
                if _es_carpeta_spam(msg.get("Carpeta")):
                    continue
                email = (msg.get("RemitenteEmail") or "").strip().lower()
                if es_permitido(email, permitidos):
                    resumen["permitidos"] += 1
                    continue

                # Bulk determinista: cabeceras o remitente con pinta de boletín.
                if bulk_activo and _es_bulk(msg):
                    sumar_reputacion(cid, email, "Visto", 1, categoria="spam", accion="SPAM")
                    sumar_reputacion(cid, email, "Spam", 1)
                    ok = _mover_spam(cuenta, cliente, msg)
                    resumen["bulk_movidos"] += 1
                    if ok:
                        resumen["spam_movidos"] += 1
                    continue

                dom = email.split("@")[-1] if "@" in email else ""
                rep_e = _reputacion(cid, "email", email) or {}
                rep_d = (_reputacion(cid, "dominio", dom) or {}) if dom else {}
                if rep_e.get("Permitido") or rep_d.get("Permitido"):
                    resumen["permitidos"] += 1
                    continue
                if int(rep_e.get("Legitimo") or 0) >= umbral or int(rep_d.get("Legitimo") or 0) >= umbral:
                    continue
                if int(rep_e.get("Spam") or 0) >= umbral or int(rep_d.get("Spam") or 0) >= umbral:
                    ok = _mover_spam(cuenta, cliente, msg)
                    resumen["spam_movidos"] += 1 if ok else 0
                    sumar_reputacion(cid, email, "Visto", 1, categoria="spam", accion="SPAM")
                    continue

                if _ya_decidido(msg["Id"]):
                    continue
                candidatos.append(msg)

        # Zona gris
        if candidatos:
            local_model = None
            if local_activo:
                local_model = _entrenar_local(_cfg_int("mailbox_local_min_muestras", 10))
            restantes = []
            for msg in candidatos:
                if local_model:
                    pred = _predecir_local(local_model, msg)
                    if pred:
                        cat, conf = pred
                        d = {"id_mensaje": int(msg["Id"]), "categoria": cat,
                             "accion": "SPAM", "confianza": conf, "campo": "DOMINIO",
                             "operador": "CONTIENE",
                             "valor": ((msg.get("RemitenteEmail") or "").split("@")[-1]).lower(),
                             "etiqueta": "spam", "motivo": "clasificador local"}
                        aplicada, movido = False, False
                        if auto_aplicar and conf >= umbral_auto:
                            aplicada, movido = _aplicar_decision(cuenta, cliente, msg, d)
                            if movido:
                                resumen["spam_movidos"] += 1
                        estado = "APLICADA" if aplicada else "PENDIENTE"
                        if _guardar_decision(cid, msg, d, "local-nb", 0, 0, estado, aplicada):
                            resumen["decisiones"] += 1
                            resumen["local_clasificados"] += 1
                        _reflejar_reputacion(cid, msg, d, aplicada, por_local=True)
                        continue
                restantes.append(msg)

            if ia_activa and restantes:
                api_key, _ = _ia_credenciales()
                if not api_key:
                    restantes = []
                else:
                    modelo = _modelo_ia()
                    lote_cfg = max(1, _cfg_int("mailbox_ia_lote", 20))
                    rest_calls, rest_msgs = _presupuesto(cid)
                    i = 0
                    while i < len(restantes) and rest_calls > 0 and rest_msgs > 0:
                        tam = min(lote_cfg, len(restantes) - i, rest_msgs)
                        lote = restantes[i:i + tam]
                        i += tam
                        try:
                            datos, tin, tout = _llamar_gemini(lote, api_key, modelo)
                        except Exception as exc:
                            print(f"[ia_filtros] Gemini fallo: {type(exc).__name__}: {str(exc)[:140]}",
                                  flush=True)
                            break
                        resumen["ia_llamadas"] += 1
                        resumen["ia_mensajes"] += len(lote)
                        _registrar_uso(cid, 1, len(lote), tin, tout)
                        rest_calls, rest_msgs = _presupuesto(cid)
                        por_id = {int(m["Id"]): m for m in lote}
                        for item in datos or ():
                            d = _normalizar_decision(item)
                            if not d:
                                continue
                            msg = por_id.get(d["id_mensaje"])
                            if not msg or _ya_decidido(msg["Id"]):
                                continue
                            # La IA puede sugerir regla DOMINIO/FROM; normalizar valor.
                            if d.get("campo") == "DOMINIO" and not d.get("valor"):
                                rem = (msg.get("RemitenteEmail") or "")
                                d["valor"] = rem.split("@")[-1].lower() if "@" in rem else ""
                            d["valor"] = (d.get("valor") or "").lower() if d.get("campo") == "DOMINIO" else (d.get("valor") or "")
                            aplicada, movido = False, False
                            if auto_aplicar and d["confianza"] >= umbral_auto and d["accion"] in ("SPAM", "ARCHIVAR", "ETIQUETAR"):
                                aplicada, movido = _aplicar_decision(cuenta, cliente, msg, d)
                                if movido:
                                    resumen["spam_movidos"] += 1
                            if aplicada:
                                estado = "APLICADA"
                            elif d["accion"] in ("NO_HACER", "REVISAR") and d["categoria"] in ("legitimo", "importante"):
                                estado = "OMITIDA"
                            else:
                                estado = "PENDIENTE"
                            if _guardar_decision(cid, msg, d, modelo, tin, tout, estado, aplicada):
                                resumen["decisiones"] += 1
                            _reflejar_reputacion(cid, msg, d, aplicada)

        # Destilación (siempre, también recoge "marcar spam" humano del último ciclo)
        resumen["reglas_creadas"] = destilar_reglas(cid, umbral)
    except Exception as exc:
        print(f"[ia_filtros] cuenta {cid}: {type(exc).__name__}: {str(exc)[:160]}", flush=True)
    return resumen
