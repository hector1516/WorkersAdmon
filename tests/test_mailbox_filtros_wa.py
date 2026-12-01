#!/usr/bin/env python3
"""
tests/test_mailbox_filtros_wa.py - pruebas de la accion NOTIFICAR_WA.

Lo que se vigila:

  - una regla de un solo uso encola el aviso y queda apagada;
  - una regla recurrente encola y SIGUE activa;
  - una regla vencida no se evalua (la consulta la filtra por Expira);
  - un duplicado (IdRegla, IdMensaje) no inserta dos filas;
  - una regla de otra accion no encola;
  - un error de la cola no tumba el sync.

La BD se dobla en memoria: se reemplazan `filas`, `una` y `ejecuta` del modulo
`mailbox_worker.filtros`. No se toca SQL Server.

    python -m unittest tests.test_mailbox_filtros_wa -v
"""
import os
import sys
import types
import unittest
from datetime import datetime
from unittest import mock

sys.modules.setdefault("pymssql", types.ModuleType("pymssql"))

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mailbox_worker import filtros                 # noqa: E402
from mailbox_worker import triaje                  # noqa: E402

PASADO = datetime(2000, 1, 1, 0, 0)
FUTURO = datetime(2999, 1, 1, 0, 0)

CUENTA = {"Id": 7, "Email": "buzon@ecc-sa.com.mx", "Alias": "Buzon"}
MSG = {
    "Id": 41, "IdCuenta": 7, "UID": "100", "Carpeta": "INBOX",
    "RemitenteNombre": "Proveedor", "RemitenteEmail": "ventas@proveedor.com",
    "ParaTexto": "buzon@ecc-sa.com.mx", "CcTexto": "", "Asunto": "Factura",
    "Extracto": "Adjuntamos la factura", "MessageId": "<m1@proveedor.com>",
    "Etiqueta": "", "Visto": 0, "Eliminado": 0,
}


def regla(**cambios):
    base = {
        "Id": 5, "IdUsuario": 3, "Prioridad": 10, "Campo": "SUBJECT",
        "Operador": "CONTIENE", "Valor": "factura", "Accion": "NOTIFICAR_WA",
        "Etiqueta": None, "LimiteEjecuciones": None, "Expira": None,
        "AdjuntosPdf": 0, "ResumenIa": 0, "VecesEjecutada": 0, "Activa": 1,
    }
    base.update(cambios)
    return base


class ClienteFalso:
    def list_folders(self):
        return []


class Doble:
    """SQL Server en memoria, solo para lo que toca este modulo."""

    def __init__(self, reglas=None, mensajes=None):
        self.reglas = list(reglas or [])
        self.mensajes = [dict(MSG)] if mensajes is None else list(mensajes)
        self.avisos = {}
        self.sqls = []
        self.marcas = []
        self.falla_cola = False

    # --- SELECT -----------------------------------------------------------
    def filas(self, sql, params=()):
        q = " ".join(str(sql).split()).upper()
        self.sqls.append((q, tuple(params or ())))
        if "HUB_MAILBOXREGLAS" in q:
            return [r for r in self.reglas if self._vigente(r)]
        if "HUB_MAILBOXAVISOSWA" in q:
            return [a for (rid, mid), a in self.avisos.items()
                    if rid == params[0] and mid == params[1]]
        if "HUB_MAILBOXMENSAJES" in q:
            return list(self.mensajes)
        return []

    def una(self, sql, params=()):
        filas = self.filas(sql, params)
        return filas[0] if filas else None

    @staticmethod
    def _vigente(r):
        if not r.get("Activa"):
            return False
        expira = r.get("Expira")
        return expira is None or expira > datetime.now()

    # --- INSERT/UPDATE ----------------------------------------------------
    def ejecuta(self, sql, params=()):
        q = " ".join(str(sql).split()).upper()
        self.sqls.append((q, tuple(params or ())))

        if "INSERT INTO HUB_MAILBOXAVISOSWA" in q:
            if self.falla_cola:
                raise RuntimeError("cola caida")
            clave = (params[0], params[1])
            if clave in self.avisos:
                return 0
            self.avisos[clave] = {
                "IdRegla": params[0], "IdMensaje": params[1],
                "IdUsuario": params[2], "Estado": "PENDIENTE",
            }
            return 1

        if "UPDATE HUB_MAILBOXREGLAS" in q:
            rid = params[0]
            for r in self.reglas:
                if r.get("Id") != rid:
                    continue
                r["VecesEjecutada"] = int(r.get("VecesEjecutada") or 0) + 1
                limite = r.get("LimiteEjecuciones")
                if limite and int(limite) > 0 and r["VecesEjecutada"] >= int(limite):
                    r["Activa"] = 0
            self.marcas.append(rid)
            return 1

        return 1


def correr(doble, ids_nuevos=(41,)):
    with mock.patch.object(filtros, "filas", doble.filas), \
            mock.patch.object(filtros, "una", doble.una), \
            mock.patch.object(filtros, "ejecuta", doble.ejecuta), \
            mock.patch.object(triaje, "bloqueos_activos", return_value=[]), \
            mock.patch.object(triaje, "esta_bloqueado", return_value=False), \
            mock.patch.object(filtros, "_responder_automaticamente", return_value=0):
        return filtros.aplicar_reglas_de_cuenta(ClienteFalso(), CUENTA,
                                                ids_nuevos=list(ids_nuevos))


class TestNotificarWa(unittest.TestCase):
    def test_regla_de_un_solo_uso_encola_y_se_apaga(self):
        r = regla(LimiteEjecuciones=1)
        doble = Doble([r])

        resumen = correr(doble)

        self.assertEqual(len(doble.avisos), 1)
        aviso = doble.avisos[(5, 41)]
        self.assertEqual(aviso["Estado"], "PENDIENTE")
        self.assertEqual(aviso["IdUsuario"], 3)
        self.assertEqual(r["Activa"], 0)
        self.assertEqual(r["VecesEjecutada"], 1)
        self.assertEqual(resumen["notificadas"], 1)
        self.assertEqual(resumen["aplicadas"], 1)

    def test_regla_recurrente_no_se_apaga(self):
        r = regla(LimiteEjecuciones=None)
        doble = Doble([r])

        resumen = correr(doble)

        self.assertEqual(len(doble.avisos), 1)
        self.assertEqual(r["Activa"], 1)
        self.assertEqual(r["VecesEjecutada"], 1)
        self.assertEqual(resumen["notificadas"], 1)

    def test_limite_alcanzado_apaga_la_regla(self):
        # VecesEjecutada 2 con limite 3: esta ejecucion llega a 3 y la apaga.
        r = regla(LimiteEjecuciones=3, VecesEjecutada=2)
        doble = Doble([r])

        correr(doble)

        self.assertEqual(r["VecesEjecutada"], 3)
        self.assertEqual(r["Activa"], 0)

    def test_regla_vencida_no_se_evalua(self):
        r = regla(Expira=PASADO)
        doble = Doble([r])

        resumen = correr(doble)

        self.assertEqual(doble.avisos, {})
        self.assertEqual(doble.marcas, [])
        self.assertEqual(resumen["notificadas"], 0)
        self.assertEqual(resumen["evaluados"], 0)

    def test_la_consulta_filtra_activas_y_vigentes(self):
        doble = Doble([regla(Expira=FUTURO)])

        correr(doble)

        sql = next(q for q, _p in doble.sqls if "HUB_MAILBOXREGLAS" in q)
        self.assertIn("R.ACTIVA = 1", sql)
        self.assertIn("EXPIRA IS NULL", sql)
        self.assertIn("EXPIRA > GETDATE()", sql)
        self.assertIn("LIMITEEJECUCIONES", sql)
        self.assertIn("ADJUNTOSPDF", sql)
        self.assertIn("RESUMENIA", sql)

    def test_duplicado_no_inserta_dos(self):
        doble = Doble([regla()])
        doble.avisos[(5, 41)] = {"IdRegla": 5, "IdMensaje": 41,
                                 "IdUsuario": 3, "Estado": "PENDIENTE"}

        resumen = correr(doble)

        self.assertEqual(len(doble.avisos), 1)
        self.assertEqual(resumen["notificadas"], 0)

    def test_regla_de_otra_accion_no_encola(self):
        r = regla(Accion="ETIQUETAR", Etiqueta="facturas")
        doble = Doble([r])

        resumen = correr(doble)

        self.assertEqual(doble.avisos, {})
        self.assertEqual(resumen["notificadas"], 0)

    def test_error_de_cola_no_tumba_el_sync(self):
        doble = Doble([regla()])
        doble.falla_cola = True

        resumen = correr(doble)

        self.assertEqual(doble.avisos, {})
        self.assertEqual(resumen["notificadas"], 0)
        self.assertEqual(resumen["evaluados"], 1)

    def test_el_sync_no_manda_whatsapp(self):
        doble = Doble([regla()])

        correr(doble)

        sentencias = [q for q, _p in doble.sqls]
        self.assertFalse(any("SEND" in q or "OPENWA" in q for q in sentencias))
        self.assertTrue(all("PENDIENTE" not in q or "INSERT" in q
                            for q in sentencias if "AVISOSWA" in q))


class TestCoincidenciaFrom(unittest.TestCase):
    def test_from_igual_compara_el_correo_no_el_nombre(self):
        mensaje = {
            "RemitenteNombre": "sales@hunsn.com",
            "RemitenteEmail": "sales@hunsn.com",
        }
        regla_from = {
            "Id": 27, "Campo": "FROM", "Operador": "IGUAL",
            "Valor": "sales@hunsn.com",
        }
        self.assertTrue(filtros.coincide(mensaje, regla_from))

    def test_from_igual_no_confunde_otro_remitente(self):
        mensaje = {
            "RemitenteNombre": "otro",
            "RemitenteEmail": "otro@hunsn.com",
        }
        regla_from = {
            "Id": 27, "Campo": "FROM", "Operador": "IGUAL",
            "Valor": "sales@hunsn.com",
        }
        self.assertFalse(filtros.coincide(mensaje, regla_from))


class TestContratoResumen(unittest.TestCase):
    def test_resumen_conserva_las_llaves_anteriores(self):
        doble = Doble([regla()])

        resumen = correr(doble)

        self.assertTrue({"evaluados", "aplicadas", "notificadas",
                         "auto_respuestas"} <= set(resumen))


if __name__ == "__main__":
    unittest.main()
