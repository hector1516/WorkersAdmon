#!/usr/bin/env python3
"""
tests/test_mailbox_ia_filtros.py - filtros de Mailbox que aprenden con IA.

Vigila el embudo de `mailbox_worker.ia_filtros`:
  - bulk por cabeceras -> Spam sin IA (cuentas configuradas);
  - permitidos (allowlist) ganan a todo;
  - reputación Spam >= umbral mueve a Spam sin llamar a IA;
  - destilación: N veredictos spam crean UNA regla (IdCuenta + Origen='ia');
  - presupuesto agotado no llama a Gemini;
  - el vocabulario de la IA se valida y nunca permite ELIMINAR;
  - auto-aplicar con confianza alta vs quedar PENDIENTE;
  - clasificador local Naive Bayes (opcional);
  - push.no_leidos_de excluye Spam/Junk/Trash;
  - filtros.py respeta permitidos y reglas con IdCuenta.

BD simulada en memoria (se parchean filas/una/ejecuta). No toca SQL Server.

    python -m unittest tests.test_mailbox_ia_filtros -v
"""
import os
import sys
import types
import unittest
from unittest import mock

sys.modules.setdefault("pymssql", types.ModuleType("pymssql"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mailbox_worker import filtros, ia_filtros, push, sync  # noqa: E402

CUENTA = {"Id": 2, "Email": "robot@ecc-sa.com.mx", "Alias": "Robot"}


def msg(**cambios):
    base = {
        "Id": 101, "IdCuenta": 2, "UID": "77", "Carpeta": "INBOX",
        "RemitenteNombre": "Tienda", "RemitenteEmail": "promo@tienda.com",
        "ParaTexto": "robot@ecc-sa.com.mx", "CcTexto": "", "Asunto": "Oferta",
        "Extracto": "Descuento especial", "MessageId": "<x@tienda.com>",
        "Etiqueta": "", "Visto": 0, "Eliminado": 0, "EsBulk": 0,
        "AutoSubmitted": 0, "TieneLista": 0, "AuthResultado": "pass",
        "InReplyTo": "", "TieneAdjuntos": 0,
    }
    base.update(cambios)
    return base


class Falso:
    """SQL Server en memoria, solo para lo que tocan estas pruebas."""

    def __init__(self, cfg=None, permitidos=None, mensajes=None, reputacion=None,
                 uso=None):
        self.cfg = dict(cfg or {})
        self.permitidos = list(permitidos or [])
        self.mensajes = list(mensajes or [])
        self.rep = dict(reputacion or {})
        self.uso = dict(uso or {})
        self.sql = []
        self.reglas = []
        self.decisiones = []

    def filas(self, sql, params=()):
        q = " ".join(str(sql).split()).upper()
        self.sql.append(("F", q, params))
        if "HUB_CONFIG" in q:
            k = params[0]
            return [{"Valor": self.cfg.get(k)}] if k in self.cfg else []
        if "HUB_MAILBOXPERMITIDOS" in q:
            cid = params[0] if params else 0
            return [p for p in self.permitidos
                    if p.get("IdCuenta") in (0, cid)]
        if "HUB_MAILBOXREPUTACION" in q and "SELECT *" in q:
            cid, tipo, valor = params[0], params[1], params[2]
            r = self.rep.get((cid, tipo, valor))
            return [r] if r else []
        if "HUB_MAILBOXREPUTACION" in q and "SPAM >=" in q:
            cid, umbral = params[0], params[1]
            out = []
            for (c, t, v), r in self.rep.items():
                if c == cid and int(r.get("Spam") or 0) >= umbral and not r.get("ReglaCreada"):
                    out.append({"Tipo": t, "Valor": v, "Spam": r.get("Spam")})
            return out
        if "HUB_MAILBOXMENSAJES" in q and "ID IN" in q:
            ids = set(params[1:])
            return [m for m in self.mensajes if m["Id"] in ids]
        if "HUB_MAILBOXIAUSO" in q:
            cid = params[0] if params else 0
            r = self.uso.get(cid)
            return [r] if r else []
        if "HUB_MAILBOXIADECISIONES" in q:
            return []
        if "HUB_MAILBOXREGLAS R" in q or "FROM HUB_MAILBOXREGLAS" in q:
            return []
        return []

    def una(self, sql, params=()):
        rows = self.filas(sql, params)
        return rows[0] if rows else None

    def ejecuta(self, sql, params=()):
        q = " ".join(str(sql).split()).upper()
        self.sql.append(("E", q, params))
        if "INSERT INTO HUB_MAILBOXREGLAS" in q:
            self.reglas.append(params)
            return 1
        if "INSERT INTO HUB_MAILBOXIAUSO" in q:
            cid = params[0]
            cur = self.uso.get(cid, {"Llamadas": 0, "Mensajes": 0})
            cur["Llamadas"] += params[1]
            cur["Mensajes"] += params[2]
            self.uso[cid] = cur
            return 1
        if "INSERT INTO HUB_MAILBOXIADECISIONES" in q:
            self.decisiones.append(params)
            return 1
        if "UPDATE HUB_MAILBOXREPUTACION SET REGLACREADA" in q and len(params) >= 3:
            r = self.rep.get((params[0], params[1], params[2]))
            if r is not None:
                r["ReglaCreada"] = 1
            return 1
        return 1


def correr(falso, nuevos_ids=(101,), ia_activa=False, auto=False, bulk=True,
           llamada_ia=None):
    """Ejecuta ia_filtros.procesar con la BD falsa y espías de IMAP."""
    cfg = dict(falso.cfg)
    cfg.setdefault("mailbox_bulk_auto_spam", "1" if bulk else "0")
    cfg.setdefault("mailbox_bulk_auto_cuentas", "2")
    cfg.setdefault("mailbox_ia_activa", "1" if ia_activa else "0")
    cfg.setdefault("mailbox_ia_cuentas", "2")
    cfg.setdefault("mailbox_ia_auto_aplicar", "1" if auto else "0")
    cfg.setdefault("mailbox_ia_umbral_auto", "0.85")
    cfg.setdefault("mailbox_ia_umbral_regla", "2")
    cfg.setdefault("mailbox_ia_lote", "20")
    cfg.setdefault("mailbox_ia_max_llamadas_dia", "40")
    cfg.setdefault("mailbox_ia_max_msgs_dia", "200")
    falso.cfg = cfg
    aplicadas = []
    movidas = []

    def fake_aplicar(cliente, cuenta, mensaje, regla, destino, destino_spam=""):
        aplicadas.append((mensaje["Id"], regla.get("Accion"), regla.get("Etiqueta")))
        if (regla.get("Accion") or "").upper() == "SPAM":
            movidas.append((mensaje["Id"], destino_spam or destino))
        return True

    def fake_llamar(lote, api_key, modelo):
        if llamada_ia:
            return llamada_ia(lote, api_key, modelo)
        return [], 0, 0

    parches = [
        mock.patch.object(ia_filtros, "filas", falso.filas),
        mock.patch.object(ia_filtros, "una", falso.una),
        mock.patch.object(ia_filtros, "ejecuta", falso.ejecuta),
        mock.patch.object(filtros, "_carpeta_por_nombre", lambda c, cand: "Spam" if "spam" in cand else "Archive"),
        mock.patch.object(filtros, "aplicar_accion", fake_aplicar),
        mock.patch.object(ia_filtros, "_ia_credenciales", lambda: ("key", "gemini-test")),
        mock.patch.object(ia_filtros, "_llamar_gemini", fake_llamar),
    ]
    with parches[0], parches[1], parches[2], parches[3], parches[4], parches[5], parches[6]:
        res = ia_filtros.procesar(CUENTA, object(), nuevos_ids=list(nuevos_ids))
    return res, aplicadas, movidas, falso


class TestEmbudo(unittest.TestCase):
    def test_es_permitido_email_y_dominio(self):
        perms = [{"Tipo": "dominio", "Valor": "ecc-sa.com.mx"},
                 {"Tipo": "email", "Valor": "cliente@empresa.com"}]
        self.assertTrue(ia_filtros.es_permitido("juan@ecc-sa.com.mx", perms))
        self.assertTrue(ia_filtros.es_permitido("sub@correo.ecc-sa.com.mx", perms))
        self.assertTrue(ia_filtros.es_permitido("Cliente@Empresa.com", perms))
        self.assertFalse(ia_filtros.es_permitido("promo@tienda.com", perms))

    def test_bulk_por_cabeceras_mueve_a_spam_sin_ia(self):
        falso = Falso(mensajes=[msg(EsBulk=1, TieneLista=1)])
        res, aplicadas, movidas, _ = correr(falso, bulk=True)
        self.assertEqual(res["bulk_movidos"], 1)
        self.assertEqual(res["spam_movidos"], 1)
        self.assertEqual(res["ia_llamadas"], 0)
        self.assertEqual(movidas, [(101, "Spam")])
        self.assertTrue(any("SPAM" == a[1] for a in aplicadas))

    def test_permitidos_ganan_a_bulk_y_no_van_a_ia(self):
        falso = Falso(
            permitidos=[{"IdCuenta": 2, "Tipo": "dominio", "Valor": "tienda.com"}],
            mensajes=[msg(EsBulk=1)],
        )
        res, aplicadas, movidas, _ = correr(falso, bulk=True, ia_activa=True)
        self.assertEqual(aplicadas, [])
        self.assertEqual(res["permitidos"], 1)
        self.assertEqual(res["bulk_movidos"], 0)
        self.assertEqual(res["ia_llamadas"], 0)

    def test_reputacion_spam_mueve_sin_ia(self):
        falso = Falso(
            mensajes=[msg(Id=103, RemitenteEmail="x@spammer.com")],
            reputacion={(2, "dominio", "spammer.com"): {"Spam": 2, "ReglaCreada": 0}},
        )
        res, aplicadas, movidas, _ = correr(falso, nuevos_ids=[103],
                                            ia_activa=True, llamada_ia=None)
        self.assertIn((103, "Spam"), movidas)
        self.assertEqual(res["spam_movidos"], 1)
        self.assertEqual(res["ia_llamadas"], 0)

    def test_destilar_crea_regla_una_sola_vez(self):
        falso = Falso(
            reputacion={(2, "dominio", "spam.com"): {"Spam": 2, "ReglaCreada": 0}},
        )
        with mock.patch.object(ia_filtros, "filas", falso.filas), \
                mock.patch.object(ia_filtros, "una", falso.una), \
                mock.patch.object(ia_filtros, "ejecuta", falso.ejecuta):
            n1 = ia_filtros.destilar_reglas(2, 2)
            n2 = ia_filtros.destilar_reglas(2, 2)
        self.assertEqual(n1, 1)
        self.assertEqual(n2, 0)
        self.assertEqual(len(falso.reglas), 1)
        params = falso.reglas[0]
        self.assertEqual(params[0], 2)        # IdCuenta
        self.assertEqual(params[1], "DOMINIO")
        self.assertEqual(params[2], "spam.com")
        self.assertTrue(falso.rep[(2, "dominio", "spam.com")]["ReglaCreada"])

    def test_reglas_por_cuenta_en_query_de_filtros(self):
        capturado = {}

        def fake_filas(sql, params=()):
            q = " ".join(sql.split())
            if "FROM HUB_MailboxReglas r" in q:
                capturado["sql"] = q
                capturado["params"] = params
                return []
            if "FROM HUB_MailboxMensajes" in q:
                return [msg()]
            return []

        with mock.patch.object(filtros, "filas", fake_filas), \
                mock.patch.object(filtros, "una", lambda s, p=(): None), \
                mock.patch.object(ia_filtros, "permitidos_activos", lambda cid: []), \
                mock.patch.object(filtros, "_responder_automaticamente", lambda c, m: 0):
            filtros.aplicar_reglas_de_cuenta(object(), CUENTA, [101])
        self.assertIn("r.IdCuenta = %s", capturado["sql"])
        self.assertEqual(capturado["params"], (2, 2, 2))

    def test_filtros_respeta_permitidos(self):
        aplicadas = []

        def fake_filas(sql, params=()):
            q = " ".join(sql.split())
            if "FROM HUB_MailboxReglas r" in q:
                return [{"Id": 1, "IdUsuario": 1, "Prioridad": 10,
                         "Campo": "SUBJECT", "Operador": "CONTIENE",
                         "Valor": "oferta", "Accion": "SPAM", "Etiqueta": "Spam",
                         "LimiteEjecuciones": None, "Expira": None,
                         "AdjuntosPdf": 1, "ResumenIa": 1}]
            if "FROM HUB_MailboxMensajes" in q:
                return [msg(RemitenteEmail="alguien@permitido.com")]
            return []

        with mock.patch.object(filtros, "filas", fake_filas), \
                mock.patch.object(filtros, "una", lambda s, p=(): None), \
                mock.patch.object(filtros, "aplicar_accion",
                                  lambda *a, **k: aplicadas.append(a) or True), \
                mock.patch.object(filtros, "_responder_automaticamente", lambda c, m: 0), \
                mock.patch.object(ia_filtros, "permitidos_activos",
                                  lambda cid: [{"Tipo": "dominio", "Valor": "permitido.com"}]):
            res = filtros.aplicar_reglas_de_cuenta(object(), CUENTA, [101])
        self.assertEqual(aplicadas, [])
        self.assertEqual(res["aplicados"] if "aplicados" in res else res["aplicadas"], 0)


class TestDecisionIA(unittest.TestCase):
    def test_extraer_json_con_fences_y_basura(self):
        self.assertEqual(ia_filtros._extraer_json('```json\n[{"id":1}]\n```'), [{"id": 1}])
        self.assertEqual(ia_filtros._extraer_json('texto [{"id":2}] fin'), [{"id": 2}])
        self.assertIsNone(ia_filtros._extraer_json("no hay json"))

    def test_normalizar_rechaza_eliminar_y_campos_invalidos(self):
        d = ia_filtros._normalizar_decision({
            "id": 5, "categoria": "spam", "accion": "ELIMINAR",
            "confianza": 1.7, "regla_sugerida": {"campo": "REMITENTE", "valor": "x"},
            "motivo": "x" * 500,
        })
        self.assertEqual(d["accion"], "REVISAR")
        self.assertEqual(d["confianza"], 1.0)
        self.assertEqual(d["campo"], "")
        self.assertEqual(len(d["motivo"]), 300)
        d2 = ia_filtros._normalizar_decision({
            "id": 6, "categoria": "spam", "accion": "SPAM", "confianza": 0.9,
            "regla_sugerida": {"campo": "DOMINIO", "operador": "CONTIENE",
                               "valor": "Tienda.com"},
        })
        self.assertEqual(d2["accion"], "SPAM")
        self.assertEqual(d2["campo"], "DOMINIO")
        self.assertEqual(d2["valor"], "Tienda.com")

    def test_presupuesto_agotado_no_llama_ia(self):
        falso = Falso(
            cfg={"mailbox_ia_max_llamadas_dia": "1"},
            mensajes=[msg(EsBulk=0, TieneLista=0, RemitenteEmail="alguien@raro.com")],
            uso={2: {"Llamadas": 1, "Mensajes": 1}},
        )
        llamadas = []
        res, aplicadas, _, _ = correr(
            falso, ia_activa=True, bulk=False,
            llamada_ia=lambda *a: llamadas.append(a) or ([], 0, 0),
        )
        self.assertEqual(llamadas, [])
        self.assertEqual(res["ia_llamadas"], 0)

    def test_ia_alta_confianza_auto_aplica_spam(self):
        falso = Falso(
            mensajes=[msg(Id=201, EsBulk=0, TieneLista=0, AuthResultado="pass",
                          RemitenteEmail="oferta@raro.com", RemitenteNombre="Oferta",
                          Asunto="Promo", Extracto="Compra ya")],
        )

        def gemini(lote, api_key, modelo):
            return ([{"id": 201, "categoria": "spam", "accion": "SPAM",
                      "confianza": 0.95, "etiqueta": "Spam",
                      "regla_sugerida": {"campo": "DOMINIO", "operador": "CONTIENE",
                                         "valor": "raro.com"},
                      "motivo": "promocion"}], 100, 20)

        res, aplicadas, movidas, _ = correr(falso, nuevos_ids=[201], ia_activa=True,
                                            auto=True, bulk=False, llamada_ia=gemini)
        self.assertEqual(res["ia_llamadas"], 1)
        self.assertIn((201, "Spam"), movidas)
        self.assertEqual(len(falso.decisiones), 1)
        # Estado APLICADA y Aplicada=1 en la fila insertada
        self.assertIn("APLICADA", falso.decisiones[0])
        self.assertEqual(falso.uso[2]["Llamadas"], 1)

    def test_ia_baja_confianza_queda_pendiente(self):
        falso = Falso(
            mensajes=[msg(Id=202, EsBulk=0, TieneLista=0, AuthResultado="pass",
                          RemitenteEmail="duda@raro.com", RemitenteNombre="Duda")],
        )

        def gemini(lote, api_key, modelo):
            return ([{"id": 202, "categoria": "spam", "accion": "SPAM",
                      "confianza": 0.4, "regla_sugerida": {}}], 50, 10)

        res, aplicadas, movidas, _ = correr(falso, nuevos_ids=[202], ia_activa=True,
                                            auto=True, bulk=False, llamada_ia=gemini)
        self.assertEqual(movidas, [])
        self.assertEqual(len(falso.decisiones), 1)
        self.assertIn("PENDIENTE", falso.decisiones[0])

    def test_no_se_llama_ia_si_dominio_tiene_regla_reputacion(self):
        # Reputación Spam=2 mueve sin IA; otro permitido tampoco va a IA.
        falso = Falso(
            permitidos=[{"IdCuenta": 2, "Tipo": "dominio", "Valor": "ok.com"}],
            mensajes=[
                msg(Id=301, RemitenteEmail="a@spam.com", EsBulk=0, TieneLista=0),
                msg(Id=302, RemitenteEmail="b@ok.com", EsBulk=0, TieneLista=0),
            ],
            reputacion={(2, "dominio", "spam.com"): {"Spam": 2, "ReglaCreada": 1}},
        )
        llamadas = []
        res, _, movidas, _ = correr(
            falso, nuevos_ids=[301, 302], ia_activa=True, bulk=False,
            llamada_ia=lambda *a: llamadas.append(a) or ([], 0, 0),
        )
        self.assertEqual(llamadas, [])
        self.assertIn((301, "Spam"), movidas)
        self.assertEqual(res["ia_llamadas"], 0)


class TestLocalYNotificaciones(unittest.TestCase):
    def test_clasificador_local_entrena_y_predice(self):
        class LocalDB:
            def filas(self, sql, params=()):
                return [
                    {"Categoria": "spam", "Asunto": "Oferta descuento exclusivo",
                     "Extracto": "Compra ya promo limitada"},
                    {"Categoria": "spam", "Asunto": "Promocion descuento",
                     "Extracto": "Oferta compra ya"},
                    {"Categoria": "spam", "Asunto": "Descuento tienda",
                     "Extracto": "Promo oferta"},
                    {"Categoria": "legitimo", "Asunto": "Factura 2026",
                     "Extracto": "Adjuntamos su factura"},
                    {"Categoria": "legitimo", "Asunto": "Solicitud cotizacion",
                     "Extracto": "Buen dia envio cotizacion"},
                    {"Categoria": "legitimo", "Asunto": "Codigo verificacion",
                     "Extracto": "Su codigo de seguridad"},
                ]
        with mock.patch.object(ia_filtros, "filas", LocalDB().filas):
            modelo = ia_filtros._entrenar_local(6)
        self.assertIsNotNone(modelo)
        pred = ia_filtros._predecir_local(modelo, {
            "Asunto": "Oferta descuento promo",
            "Extracto": "Compra ya",
        })
        self.assertIsNotNone(pred)
        self.assertEqual(pred[0], "spam")

    def test_push_no_leidos_excluye_spam(self):
        capt = {}

        def fake_una(sql, params=()):
            capt["sql"] = " ".join(sql.split()).lower()
            return {"n": 3}

        with mock.patch.object(push, "una", fake_una):
            n = push.no_leidos_de(2)
        self.assertEqual(n, 3)
        self.assertIn("not in", capt["sql"])
        self.assertIn("spam", capt["sql"])
        self.assertIn("eliminado = 0", capt["sql"])

    def test_sync_nuevos_notificables_excluye_spam(self):
        capt = {}

        def fake_una(sql, params=()):
            capt["sql"] = " ".join(sql.split()).lower()
            return {"n": 2}

        with mock.patch.object(sync, "una", fake_una):
            n = sync._nuevos_notificables([1, 2, 3])
        self.assertEqual(n, 2)
        self.assertIn("not in", capt["sql"])
        self.assertIn("spam", capt["sql"])


if __name__ == "__main__":
    unittest.main()
