"""
Pruebas de la justificación de asistencia por WhatsApp
(wa_asistencia_acciones.py).

Lo que se vigila:

  · que se entiendan «ayer», «hoy», «antier» y las fechas numéricas;
  · que el flujo pida fecha, tipo y motivo cuando faltan;
  · que el resumen solo guarde con «sí» y que la fila quede PENDIENTE;
  · que no se pueda justificar un día futuro ni de hace más de 31 días;
  · que una solicitud pendiente del mismo día y tipo no se duplique;
  · que «no» cancele sin insertar y que un desconocido o un grupo no entren;
  · que NUNCA se modifique la asistencia ya registrada (solo se inserta la
    solicitud en su propia tabla).

La base y el insertador se doblan: no se toca SQL Server.

    python -m unittest tests.test_wa_asistencia_acciones -v
"""
import os
import sys
import unittest
from datetime import date, timedelta

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_asistencia_acciones as wa  # noqa: E402
from tz_mx import now_mx  # noqa: E402

CHAT = "528111111111@c.us"
PERSONA = {"id": 7, "nombre": "Daniel Perez", "telefono": "528111111111"}
HOY = now_mx().date()


def datos(texto=None):
    return {"chat_id": CHAT, "telefono": PERSONA["telefono"], "texto": texto,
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


class AsistenciaAccionesWa(unittest.TestCase):
    def setUp(self):
        self.estado = None
        self.escritos = []
        self.insertados = []
        self.pendiente = False
        self.conexion = ConexionFalsa()
        self._guardados = []
        self.doblar(wa, "_conexion", lambda: self.conexion)
        self.doblar(wa, "_leer_estado", self._leer_estado)
        self.doblar(wa, "_escribir_estado", self._escribir_estado)
        self.doblar(wa, "_hay_pendiente",
                    lambda conn, id_usuario, fecha, tipo: self.pendiente)
        self.doblar(wa, "_insertar", self._insertar)
        self.doblar(wa, "_whatsapp_activo", lambda: True)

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
        self.escritos.append({"paso": paso, "datos": dict(datos)})
        self.estado = {
            "id": estado_id or (len(self.escritos) + 100),
            "paso": paso, "datos": dict(datos),
            "chat_id": chat_id, "id_usuario": id_usuario,
        }
        return self.estado["id"]

    def _insertar(self, conn, id_usuario, fecha, tipo, motivo):
        self.insertados.append({"id_usuario": id_usuario, "fecha": fecha,
                                "tipo": tipo, "motivo": motivo})
        return 21

    # ── utilidades ──────────────────────────────────────────────────────────
    def atender(self, texto=None, persona=PERSONA):
        return wa.atender(datos(texto), persona=persona)

    # ── fecha y tipo ────────────────────────────────────────────────────────
    def test_fecha_de_ayer_hoy_antier_y_numerica(self):
        hoy = date(2026, 11, 28)
        self.assertEqual(wa.fecha_de("de ayer", hoy), date(2026, 11, 27))
        self.assertEqual(wa.fecha_de("hoy", hoy), date(2026, 11, 28))
        self.assertEqual(wa.fecha_de("antier", hoy), date(2026, 11, 26))
        self.assertEqual(wa.fecha_de("el 21/11/2026", hoy),
                         date(2026, 11, 21))
        self.assertEqual(wa.fecha_de("el 21/11", hoy), date(2026, 11, 21))
        self.assertEqual(wa.fecha_de("2026-11-21", hoy), date(2026, 11, 21))
        self.assertIsNone(wa.fecha_de("sin fecha", hoy))

    def test_tipo_de(self):
        self.assertEqual(wa.tipo_de("justificar retardo"), wa.TIPO_RETARDO)
        self.assertEqual(wa.tipo_de("llegué tarde"), wa.TIPO_RETARDO)
        self.assertEqual(wa.tipo_de("justificar falta"), wa.TIPO_FALTA)
        self.assertEqual(wa.tipo_de("no fui"), wa.TIPO_FALTA)
        self.assertIsNone(wa.tipo_de("justificar"))

    def test_motivo_de(self):
        self.assertEqual(wa.motivo_de("justificar falta por cita médica"),
                         "cita médica")
        self.assertEqual(wa.motivo_de("justificar falta"), "")

    def test_pide_solo_justificaciones(self):
        self.assertTrue(wa.pide("justificar retardo de ayer"))
        self.assertTrue(wa.pide("justificar falta por enfermedad"))
        self.assertTrue(wa.pide("quiero justificar mi asistencia"))
        self.assertFalse(wa.pide("¿cuántos vales tengo?"))
        self.assertFalse(wa.pide("mi asistencia de ayer"))
        self.assertFalse(wa.pide("hola"))

    # ── flujo completo ──────────────────────────────────────────────────────
    def test_una_frase_arma_el_resumen_y_guarda_con_si(self):
        respuesta = self.atender(
            "justificar retardo de ayer por cita médica")
        self.assertIn("Fecha: " + (HOY - timedelta(days=1)).strftime("%d/%m/%Y"),
                      respuesta)
        self.assertIn("Tipo: retardo", respuesta)
        self.assertIn("Motivo: cita médica", respuesta)
        self.assertIn("pendiente de aprobación", respuesta)
        self.assertEqual(self.estado["paso"], wa.PASO_CONFIRMAR)
        self.assertEqual(self.insertados, [])

        respuesta = self.atender("sí")
        self.assertEqual(len(self.insertados), 1)
        enviado = self.insertados[0]
        self.assertEqual(enviado["id_usuario"], PERSONA["id"])
        self.assertEqual(enviado["fecha"], HOY - timedelta(days=1))
        self.assertEqual(enviado["tipo"], wa.TIPO_RETARDO)
        self.assertEqual(enviado["motivo"], "cita médica")
        self.assertIn("pendiente de aprobación", respuesta)
        self.assertIn("no se modifica", respuesta)
        self.assertIn("Folio: 21", respuesta)
        self.assertEqual(self.estado["paso"], wa.PASO_HECHO)

    def test_pide_fecha_tipo_y_motivo_uno_por_uno(self):
        respuesta = self.atender("justificar mi asistencia")
        self.assertIn("Qué día", respuesta)
        self.assertEqual(self.estado["datos"]["espera"], "fecha")

        respuesta = self.atender("ayer")
        self.assertIn("retardo o una falta", respuesta)
        self.assertEqual(self.estado["datos"]["espera"], "tipo")

        respuesta = self.atender("falta")
        self.assertIn("motivo", respuesta.lower())
        self.assertEqual(self.estado["datos"]["espera"], "motivo")

        respuesta = self.atender("trámite en el IMSS")
        self.assertIn("Motivo: trámite en el IMSS", respuesta)
        self.assertEqual(self.estado["paso"], wa.PASO_CONFIRMAR)
        self.assertEqual(self.insertados, [])

    def test_sin_confirmacion_no_inserta(self):
        self.atender("justificar falta de ayer por enfermedad")
        respuesta = self.atender("espera")
        self.assertIn("sí", respuesta.lower())
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa.PASO_CONFIRMAR)

    def test_cancela_no_inserta(self):
        self.atender("justificar falta de ayer por enfermedad")
        respuesta = self.atender("no")
        self.assertIn("Cancelé", respuesta)
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa.PASO_CANCELADO)

    def test_cancelar_cierra_la_accion(self):
        self.atender("justificar falta")
        self.assertTrue(wa.cancelar(CHAT))
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa.PASO_CANCELADO)
        self.assertFalse(wa.cancelar(CHAT))

    # ── lo que no se guarda ─────────────────────────────────────────────────
    def test_fecha_futura_no_avanza(self):
        self.atender("justificar falta")
        manana = (HOY + timedelta(days=2)).strftime("%d/%m/%Y")
        respuesta = self.atender(manana)
        self.assertIn("todavía no pasa", respuesta)
        self.assertEqual(self.estado["datos"]["espera"], "fecha")
        self.assertEqual(self.insertados, [])

    def test_fecha_muy_vieja_no_avanza(self):
        self.atender("justificar falta")
        respuesta = self.atender("01/01/2020")
        self.assertIn("últimos 31 días", respuesta)
        self.assertEqual(self.estado["datos"]["espera"], "fecha")
        self.assertEqual(self.insertados, [])

    def test_motivo_corto_no_avanza(self):
        self.atender("justificar falta de ayer")
        respuesta = self.atender("ok")
        self.assertIn("al menos 3 caracteres", respuesta)
        self.assertEqual(self.estado["datos"]["espera"], "motivo")
        self.assertEqual(self.insertados, [])

    def test_pendiente_duplicada_no_inserta(self):
        self.pendiente = True
        self.atender("justificar falta de ayer por enfermedad")
        respuesta = self.atender("sí")
        self.assertIn("Ya hay una justificación pendiente", respuesta)
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa.PASO_DUPLICADO)

    def test_revalida_fecha_al_confirmar(self):
        self.atender("justificar falta de ayer por enfermedad")
        self.estado["datos"]["fecha"] = HOY + timedelta(days=2)
        respuesta = self.atender("sí")
        self.assertIn("todavía no pasa", respuesta)
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa.PASO_ERROR)

    # ── lo que no entra ─────────────────────────────────────────────────────
    def test_desconocido_no_entra(self):
        self.assertIsNone(self.atender("justificar falta", persona={}))
        self.assertEqual(self.escritos, [])
        self.assertEqual(self.insertados, [])

    def test_grupo_no_entra(self):
        grupo = datos("justificar falta")
        grupo["chat_id"] = "120363407857907731@g.us"
        self.assertIsNone(wa.atender(grupo, persona=PERSONA))
        self.assertEqual(self.escritos, [])

    def test_canal_apagado_no_entra(self):
        self.doblar(wa, "_whatsapp_activo", lambda: False)
        self.assertIsNone(self.atender("justificar falta"))
        self.assertEqual(self.escritos, [])

    def test_consulta_normal_no_abre_la_accion(self):
        self.assertIsNone(self.atender("¿cuántos vales tengo?"))
        self.assertIsNone(self.atender("mi asistencia de ayer"))
        self.assertEqual(self.escritos, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
