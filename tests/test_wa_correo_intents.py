"""
Pruebas de las reglas temporales de aviso de correo por WhatsApp
(wa_correo_intents.py).

Lo que se vigila:

  · que se entiendan el correo completo y el dominio suelto, y que se rechacen
    direcciones invalidas;
  · que por omision la regla sea solo el proximo correo (limite 1, sin caducar);
  · que «todos», «siempre», «cada correo» o «por N dias» la hagan recurrente;
  · que no se cree nada sin un «si» explicito y que «no» cancele;
  · que no se cree sin al menos una cuenta asignada;
  · que listar y cancelar solo vean las reglas del propio usuario;
  · que «solicitar vale» siga llegando a su modulo y no se lo trague el correo.

La base se dobla en memoria: no se toca SQL Server.

    python -m unittest tests.test_wa_correo_intents -v
"""
import os
import sys
import unittest
from datetime import timedelta

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_bot  # noqa: E402
import wa_correo_intents as wa  # noqa: E402
import wa_vales_solicitud  # noqa: E402
from tz_mx import now_mx  # noqa: E402

CHAT = "528111111111@c.us"
PERSONA = {"id": 7, "nombre": "Daniel Perez", "telefono": "528111111111"}
CUENTAS = [{"id": 1, "nombre": "Ventas"}, {"id": 2, "nombre": "Soporte"}]


def datos(texto=None, chat=CHAT):
    return {"chat_id": chat, "telefono": PERSONA["telefono"], "texto": texto,
            "tipo": "text"}


class ConexionFalsa:
    def __init__(self):
        self.commits = 0
        self.rollbacks = 0

    def cursor(self, *args, **kwargs):
        return object()

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


class CorreoIntentsWa(unittest.TestCase):
    def setUp(self):
        self.estado = None
        self.cuentas = list(CUENTAS)
        self.insertados = []
        self.reglas = []
        self.apagadas = []
        self.duplicada = False
        self.conexion = ConexionFalsa()
        self._guardados = []
        self.doblar(wa, "_conexion", lambda: self.conexion)
        self.doblar(wa, "_leer_estado", self._leer_estado)
        self.doblar(wa, "_escribir_estado", self._escribir_estado)
        self.doblar(wa, "_cuentas", self._cuentas)
        self.doblar(wa, "_regla_activa", lambda *a, **k: self.duplicada)
        self.doblar(wa, "_insertar_regla", self._insertar_regla)
        self.doblar(wa, "_reglas_activas", lambda *a, **k: list(self.reglas))
        self.doblar(wa, "_apagar_regla", self._apagar_regla)

    def tearDown(self):
        for obj, nombre, original in reversed(self._guardados):
            setattr(obj, nombre, original)

    def doblar(self, obj, nombre, valor):
        self._guardados.append((obj, nombre, getattr(obj, nombre)))
        setattr(obj, nombre, valor)

    # ── dobles ──────────────────────────────────────────────────────────────
    def _leer_estado(self, chat_id, conn=None):
        if not self.estado:
            return None
        if self.estado.get("paso") in wa.FINALES:
            return None
        return self.estado

    def _escribir_estado(self, chat_id, id_usuario, paso, datos, conn=None,
                         estado_id=None):
        self.estado = {
            "id": estado_id or (len(self.insertados) + 100),
            "paso": paso, "datos": dict(datos),
            "chat_id": chat_id, "id_usuario": id_usuario,
        }
        return self.estado["id"]

    def _cuentas(self, id_usuario, conn=None):
        return list(self.cuentas)

    def _insertar_regla(self, id_usuario, campo, valor, limite, expira,
                        conn=None):
        self.insertados.append({
            "id_usuario": id_usuario, "campo": campo, "valor": valor,
            "limite": limite, "expira": expira, "conn": conn,
        })
        return 31

    def _apagar_regla(self, id_usuario, campo, valor, conn=None):
        self.apagadas.append((id_usuario, campo, valor))
        return 1

    # ── utilidades ──────────────────────────────────────────────────────────
    def atender(self, texto, persona=PERSONA):
        return wa.atender(datos(texto), persona=persona)

    # ── parseo ──────────────────────────────────────────────────────────────
    def test_objetivo_correo_y_dominio(self):
        self.assertEqual(
            wa.objetivo_de("notifícame el próximo correo de Sales@Hunsn.com"),
            ("FROM", "sales@hunsn.com", "sales@hunsn.com"))
        self.assertEqual(
            wa.objetivo_de("avísame cuando llegue un correo de hunsn.com"),
            ("DOMINIO", "hunsn.com", "hunsn.com"))
        self.assertEqual(wa.objetivo_de("notifícame"), ("", "", ""))

    def test_correo_invalido(self):
        self.assertEqual(wa.correo_de("sales@hunsn"), "")
        self.assertEqual(wa.correo_de("sales@hunsn..com"), "")
        self.assertEqual(wa.correo_de("@hunsn.com"), "")
        self.assertEqual(wa.correo_de("sales@hunsn.com"),
                         "sales@hunsn.com")

    def test_recurrencia(self):
        self.assertEqual(wa.recurrencia_de("notifícame el próximo correo de a@b.com"),
                         (False, 0))
        self.assertEqual(wa.recurrencia_de("notifícame los correos por 7 días"),
                         (True, 7))
        self.assertEqual(wa.recurrencia_de("notifícame los correos por 3 dias"),
                         (True, 3))
        self.assertEqual(wa.recurrencia_de("notifícame todos los correos"),
                         (True, wa.DIAS_DEFECTO))
        self.assertEqual(wa.recurrencia_de("avísame siempre que llegue"),
                         (True, wa.DIAS_DEFECTO))

    def test_pide_solo_reglas_de_correo(self):
        self.assertTrue(wa.pide("notifícame el próximo correo de sales@hunsn.com"))
        self.assertTrue(wa.pide("avísame cuando llegue un correo de sales@hunsn.com"))
        self.assertTrue(wa.pide("mis reglas de correo"))
        self.assertTrue(wa.pide("cancela la regla de sales@hunsn.com"))
        self.assertFalse(wa.pide("busca correos de Fersinsa"))
        self.assertFalse(wa.pide("solicitar vale"))
        self.assertFalse(wa.pide("hola"))

    # ── crear ───────────────────────────────────────────────────────────────
    def test_por_omision_solo_el_proximo_correo_y_crea_con_si(self):
        respuesta = self.atender(
            "notifícame el próximo correo de sales@hunsn.com")
        self.assertIn("solo el próximo correo", respuesta)
        self.assertIn("Cuentas: Ventas, Soporte", respuesta)
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa.PASO_CONFIRMAR)

        respuesta = self.atender("sí")
        self.assertEqual(len(self.insertados), 1)
        enviado = self.insertados[0]
        self.assertEqual(enviado["id_usuario"], PERSONA["id"])
        self.assertEqual(enviado["campo"], "FROM")
        self.assertEqual(enviado["valor"], "sales@hunsn.com")
        self.assertEqual(enviado["limite"], 1)
        self.assertIsNone(enviado["expira"])
        self.assertIn("Regla creada", respuesta)
        self.assertIn("Ventas, Soporte", respuesta)

    def test_confirmar_dos_veces_no_crea_dos_reglas(self):
        self.atender("notifícame el próximo correo de sales@hunsn.com")
        self.atender("sí")
        self.atender("sí")
        self.assertEqual(len(self.insertados), 1)

    def test_recurrente_por_dias(self):
        respuesta = self.atender(
            "notifícame los correos de sales@hunsn.com por 7 días")
        self.assertIn("durante 7 días", respuesta)
        self.assertIn("sin límite", respuesta)
        self.atender("sí")
        enviado = self.insertados[0]
        self.assertIsNone(enviado["limite"])
        self.assertIsNotNone(enviado["expira"])
        delta = enviado["expira"] - now_mx()
        self.assertGreaterEqual(delta, timedelta(days=6, hours=23))
        self.assertLessEqual(delta, timedelta(days=7, minutes=1))

    def test_recurrente_por_omision_siete_dias(self):
        self.atender("notifícame todos los correos de sales@hunsn.com")
        self.atender("sí")
        enviado = self.insertados[0]
        self.assertIsNone(enviado["limite"])
        delta = enviado["expira"] - now_mx()
        self.assertGreaterEqual(delta, timedelta(days=6, hours=23))

    def test_dominio_suelto(self):
        respuesta = self.atender("avísame cuando llegue un correo de hunsn.com")
        self.assertIn("Dominio: hunsn.com", respuesta)
        self.atender("sí")
        enviado = self.insertados[0]
        self.assertEqual(enviado["campo"], "DOMINIO")
        self.assertEqual(enviado["valor"], "hunsn.com")

    def test_sin_si_no_crea(self):
        self.atender("notifícame el próximo correo de sales@hunsn.com")
        respuesta = self.atender("espera")
        self.assertIn("Responde «sí»", respuesta)
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa.PASO_CONFIRMAR)

    def test_no_cancela(self):
        self.atender("notifícame el próximo correo de sales@hunsn.com")
        respuesta = self.atender("no")
        self.assertIn("Cancelé", respuesta)
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa.PASO_CANCELADO)

    def test_duplicada_no_inserta(self):
        self.duplicada = True
        self.atender("notifícame el próximo correo de sales@hunsn.com")
        respuesta = self.atender("sí")
        self.assertIn("Ya tenías una regla activa", respuesta)
        self.assertEqual(self.insertados, [])

    # ── lo que no entra ─────────────────────────────────────────────────────
    def test_sin_cuentas_no_crea(self):
        self.cuentas = []
        respuesta = self.atender(
            "notifícame el próximo correo de sales@hunsn.com")
        self.assertIn("ninguna cuenta de Mailbox", respuesta)
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa.PASO_ERROR)

    def test_correo_invalido_pide_uno(self):
        respuesta = self.atender(
            "notifícame el próximo correo de sales@hunsn")
        self.assertIn("Escríbelo completo", respuesta)
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa.PASO_CAPTURA)

        respuesta = self.atender("sales@hunsn.com")
        self.assertIn("solo el próximo correo", respuesta)
        self.assertEqual(self.estado["paso"], wa.PASO_CONFIRMAR)

    def test_desconocido_no_entra(self):
        self.assertIsNone(self.atender("mis reglas de correo", persona={}))

    def test_grupo_no_entra(self):
        self.assertIsNone(wa.atender(datos("mis reglas de correo",
                                           chat="120363407857907731@g.us"),
                                     persona=PERSONA))

    # ── listar y cancelar ───────────────────────────────────────────────────
    def test_listar(self):
        self.reglas = [{
            "Id": 5, "Campo": "FROM", "Operador": "IGUAL",
            "Valor": "sales@hunsn.com", "LimiteEjecuciones": 1,
            "Expira": None, "VecesEjecutada": 2,
        }]
        respuesta = self.atender("mis reglas de correo")
        self.assertIn("sales@hunsn.com", respuesta)
        self.assertIn("Ventas, Soporte", respuesta)
        self.assertIn("solo el próximo correo", respuesta)
        self.assertIn("Ejecutada: 2", respuesta)

    def test_listar_sin_reglas(self):
        respuesta = self.atender("mis reglas de correo")
        self.assertIn("No tienes reglas de correo activas", respuesta)

    def test_cancelar_regla(self):
        respuesta = self.atender("cancela la regla de sales@hunsn.com")
        self.assertIn("apagué la regla", respuesta)
        self.assertEqual(self.apagadas,
                         [(PERSONA["id"], "FROM", "sales@hunsn.com")])

    def test_cancelar_sin_correo_pide_uno(self):
        respuesta = self.atender("cancela la regla")
        self.assertIn("Dime de qué correo", respuesta)
        self.assertEqual(self.apagadas, [])

    # ── lo que ya funcionaba ────────────────────────────────────────────────
    def test_solicitar_vale_sigue_funcionando(self):
        kb = {
            "empresa_telefono": "", "empresa_whatsapp": "",
            "direccion": "", "horario_texto": wa_bot.HORARIO_TEXTO,
            "horario_lv": "09:00 a 18:30", "horario_sab": "09:30 a 13:30",
            "rutas": {}, "servicios": [],
            "personal": [{"id": 7, "nombre": "Daniel Perez",
                          "telefono": PERSONA["telefono"]}],
            "ia": "0", "sarcasmo": "0",
        }
        originales = (wa_vales_solicitud.pide, wa_vales_solicitud.atender)
        wa_vales_solicitud.pide = lambda texto: "vale" in texto
        wa_vales_solicitud.atender = lambda datos, persona=None, conn=None: (
            "Flujo de solicitud de vale.")
        try:
            respuesta = wa_bot.responder(CHAT, PERSONA["telefono"],
                                         "solicitar vale", kb=kb)
        finally:
            wa_vales_solicitud.pide, wa_vales_solicitud.atender = originales
        self.assertIn("Flujo de solicitud de vale", respuesta)


if __name__ == "__main__":
    unittest.main(verbosity=2)
