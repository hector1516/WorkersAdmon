"""
Pruebas de la solicitud de vale por WhatsApp (wa_vales_solicitud.py).

Lo que se vigila:

  · que el flujo pida el monto cuando falta;
  · que proponga el vehículo asignado y pida confirmación;
  · que un vehículo dicho por placa/modelo se confirme antes de usarlo y que
    la ambigüedad pida la placa;
  · que muestre el resumen y solo con «sí» inserte;
  · que el INSERT lleve el `IdSolicitante` de quien escribe y el estado de
    Field (`PENDIENTE`, o `APROBADO` si pasan los criterios);
  · que «no» cancele sin insertar;
  · que sin vehículo asignado no guarde;
  · que un vale del mismo vehículo hoy no se duplique;
  · que pedir más de un vale no guarde nada;
  · que un desconocido nunca entre y que una consulta no abra la acción.

La base, el insertador y los efectos se doblan: no se toca SQL Server, no se
crea un vale real y no sale ningún aviso.

    python -m unittest tests.test_wa_vales_solicitud -v
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_vales_solicitud  # noqa: E402

CHAT = "528111111111@c.us"
PERSONA = {"id": 7, "nombre": "Daniel Perez", "telefono": "528111111111"}
VEHICULO = {"id": 9, "marca": "Nissan NP300", "placas": "ABC-123"}
CLIENTE = {"id": "C001", "nombre": "Cementos del Norte"}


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


def datos(texto=None):
    return {"chat_id": CHAT, "telefono": PERSONA["telefono"], "texto": texto,
            "tipo": "text"}


class ValesSolicitudWa(unittest.TestCase):
    def setUp(self):
        self.estado = None
        self.escritos = []
        self.insertados = []
        self.aprobados = []
        self.avisados = []
        self.vehiculo = dict(VEHICULO)
        self.candidatos = []
        self.cliente = dict(CLIENTE)
        self.previo = None
        self.saldo = 5000.0
        self.criterios = (False, ["límite semanal usuario"])
        self.conexion = ConexionFalsa()
        self._guardados = []
        self.doblar(wa_vales_solicitud, "_conexion", lambda: self.conexion)
        self.doblar(wa_vales_solicitud, "_leer_estado", self._leer_estado)
        self.doblar(wa_vales_solicitud, "_escribir_estado", self._escribir_estado)
        self.doblar(wa_vales_solicitud, "_vehiculo",
                    lambda id_usuario, conn=None: self.vehiculo)
        self.doblar(wa_vales_solicitud, "_buscar_vehiculos",
                    lambda texto, conn=None: list(self.candidatos))
        self.doblar(wa_vales_solicitud, "_cliente", self._cliente)
        self.doblar(wa_vales_solicitud, "_vale_hoy",
                    lambda id_automovil, conn=None: self.previo)
        self.doblar(wa_vales_solicitud, "_saldo",
                    lambda conn=None: self.saldo)
        self.doblar(wa_vales_solicitud, "_placa",
                    lambda id_automovil, conn=None: "ABC-123")
        self.doblar(wa_vales_solicitud, "_insertar", self._insertar)
        self.doblar(wa_vales_solicitud, "_evaluar_criterios",
                    lambda conn, id_usuario, id_automovil: self.criterios)
        self.doblar(wa_vales_solicitud, "_aprobar", self._aprobar)
        self.doblar(wa_vales_solicitud, "_avisar", self._avisar)

    def tearDown(self):
        for obj, nombre, original in reversed(self._guardados):
            setattr(obj, nombre, original)

    def doblar(self, obj, nombre, valor):
        self._guardados.append((obj, nombre, getattr(obj, nombre)))
        setattr(obj, nombre, valor)

    # ── dobles ──────────────────────────────────────────────────────────────
    def _leer_estado(self, chat_id, conn=None):
        """Como el real: una fila final deja el chat sin acción en curso."""
        if not self.estado:
            return None
        if self.estado.get("paso") in wa_vales_solicitud.FINALES:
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

    def _cliente(self, nombre, conn=None):
        buscado = str(nombre or "").strip().lower()
        completo = self.cliente["nombre"].lower()
        if not buscado or buscado not in completo:
            return None, "no_existe"
        return dict(self.cliente), ""

    def _insertar(self, datos, id_usuario, placa, conn):
        self.insertados.append({"id_usuario": id_usuario,
                                "vehiculo": datos.get("vehiculo"),
                                "cliente": datos.get("cliente"),
                                "descripcion": datos.get("descripcion"),
                                "placa": placa})
        return 55

    def _aprobar(self, conn, vale_id, id_usuario):
        self.aprobados.append((vale_id, id_usuario))

    def _avisar(self, usuario, datos):
        self.avisados.append((usuario, dict(datos)))

    # ── utilidades ──────────────────────────────────────────────────────────
    def atender(self, texto=None, persona=PERSONA):
        return wa_vales_solicitud.atender(datos(texto), persona=persona)

    def hasta_resumen(self):
        """Recorre vale -> cliente -> confirmación -> motivo."""
        self.atender("solicitar vale")
        self.atender("Cementos del Norte")
        self.atender("sí")
        return self.atender("Mantenimiento de planta")

    # ── monto y vehículo ────────────────────────────────────────────────────
    def test_arranca_con_un_vale_y_pide_cliente(self):
        respuesta = self.atender("solicitar vale")
        self.assertIn("Nissan NP300", respuesta)
        self.assertIn("ABC-123", respuesta)
        self.assertIn("cliente", respuesta.lower())
        self.assertEqual(self.estado["paso"], wa_vales_solicitud.PASO_CAPTURA)
        self.assertEqual(self.estado["datos"]["espera"], "cliente")
        self.assertEqual(self.insertados, [])

    def test_una_sola_frase_llena_cliente_y_proyecto(self):
        respuesta = self.atender(
            "solicitar vale para Cementos proyecto Mantenimiento de planta")
        self.assertIn("Cementos del Norte", respuesta)
        self.assertIn("correcto", respuesta.lower())
        self.assertEqual(self.estado["datos"]["descripcion"],
                         "Mantenimiento de planta")

    def test_monto_desde_el_primer_mensaje(self):
        respuesta = self.atender("solicitar vale de 500")
        self.assertIn("Nissan NP300", respuesta)
        self.assertIn("cliente", respuesta.lower())

    # ── resumen y confirmación ──────────────────────────────────────────────
    def test_resumen_y_confirmacion(self):
        respuesta = self.hasta_resumen()
        self.assertIn("Monto: $500.00", respuesta)
        self.assertIn("Vehículo: Nissan NP300 ABC-123", respuesta)
        self.assertIn("Cliente: Cementos del Norte", respuesta)
        self.assertIn("Motivo: Mantenimiento de planta", respuesta)
        self.assertIn("sí", respuesta.lower())
        self.assertEqual(self.estado["paso"], wa_vales_solicitud.PASO_CONFIRMAR)
        self.assertEqual(self.insertados, [])

    def test_sin_confirmacion_no_inserta(self):
        self.hasta_resumen()
        respuesta = self.atender("espera")
        self.assertIn("sí", respuesta.lower())
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa_vales_solicitud.PASO_CONFIRMAR)

    def test_confirma_inserta_con_el_idusuario_y_el_estado_de_field(self):
        self.hasta_resumen()
        respuesta = self.atender("sí")
        self.assertEqual(len(self.insertados), 1)
        enviado = self.insertados[0]
        self.assertEqual(enviado["id_usuario"], PERSONA["id"])
        self.assertEqual(enviado["vehiculo"], VEHICULO)
        self.assertEqual(enviado["cliente"], CLIENTE)
        self.assertEqual(enviado["descripcion"], "Mantenimiento de planta")
        self.assertEqual(enviado["placa"], "ABC-123")
        self.assertIn("VL-00055", respuesta)
        self.assertIn("pendiente de aprobación", respuesta)
        self.assertIn("usarlo en OxxoGas", respuesta)
        self.assertNotIn("worker", respuesta)
        self.assertNotIn("Field", respuesta)
        self.assertEqual(self.estado["paso"], wa_vales_solicitud.PASO_HECHO)
        self.assertEqual(self.estado["datos"]["estatus"], "PENDIENTE")
        self.assertEqual(len(self.avisados), 1)

    def test_auto_aprobado_como_field(self):
        self.criterios = (True, [])
        self.hasta_resumen()
        respuesta = self.atender("sí")
        self.assertEqual(self.aprobados, [(55, PERSONA["id"])])
        self.assertIn("Ya está aprobado", respuesta)
        self.assertNotIn("worker", respuesta)
        self.assertNotIn("auto-aprob", respuesta)
        self.assertEqual(self.estado["datos"]["estatus"], "APROBADO")

    # ── cancelar ────────────────────────────────────────────────────────────
    def test_cancela_no_inserta(self):
        self.hasta_resumen()
        respuesta = self.atender("no")
        self.assertIn("Cancelé", respuesta)
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa_vales_solicitud.PASO_CANCELADO)

    def test_cliente_parcial_pide_confirmacion(self):
        self.cliente["exacto"] = False
        self.atender("solicitar vale")
        self.atender("sí")
        respuesta = self.atender("Cementos")
        self.assertIn("Cementos del Norte", respuesta)
        self.assertIn("correcto", respuesta.lower())
        self.assertEqual(self.estado["datos"]["espera"], "confirmar_cliente")
        respuesta = self.atender("sí")
        self.assertIn("motivo", respuesta.lower())
        self.assertEqual(self.estado["datos"]["cliente"], self.cliente)
        self.assertEqual(self.insertados, [])

    def test_cliente_parcial_si_no_es_pide_otro(self):
        self.cliente["exacto"] = False
        self.atender("solicitar vale")
        self.atender("sí")
        self.atender("Cementos")
        respuesta = self.atender("no")
        self.assertIn("otra parte del nombre", respuesta)
        self.assertEqual(self.estado["paso"], wa_vales_solicitud.PASO_CAPTURA)
        self.assertNotEqual(self.estado["paso"],
                            wa_vales_solicitud.PASO_CANCELADO)

    def test_cancelar_a_mitad_del_flujo_tambien_sirve(self):
        self.atender("solicitar vale")
        respuesta = self.atender("cancelar")
        self.assertIn("Cancelé", respuesta)
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa_vales_solicitud.PASO_CANCELADO)

    def test_cancelar_cierra_la_accion_sin_insertar(self):
        self.atender("solicitar vale")
        self.assertTrue(wa_vales_solicitud.cancelar(CHAT))
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa_vales_solicitud.PASO_CANCELADO)
        self.assertFalse(wa_vales_solicitud.cancelar(CHAT))

    # ── vehículo dicho por la persona ───────────────────────────────────────
    def test_vehiculo_por_placa_se_confirma_antes_de_usarlo(self):
        self.candidatos = [{"id": 21, "marca": "Ford Ranger",
                            "placas": "XYZ-987"}]
        respuesta = self.atender("solicitar vale vehiculo: XYZ-987")
        self.assertIn("Ford Ranger", respuesta)
        self.assertIn("XYZ-987", respuesta)
        self.assertIn("correcto", respuesta.lower())
        self.assertEqual(self.estado["datos"]["espera"],
                         "confirmar_vehiculo")
        self.assertEqual(self.insertados, [])

        respuesta = self.atender("sí")
        self.assertIn("cliente", respuesta.lower())
        self.assertEqual(self.estado["datos"]["vehiculo"]["id"], 21)
        self.assertNotEqual(self.estado["datos"]["vehiculo"]["id"],
                            VEHICULO["id"])

    def test_vehiculo_confirmado_es_el_del_vale(self):
        self.candidatos = [{"id": 21, "marca": "Ford Ranger",
                            "placas": "XYZ-987"}]
        self.atender("solicitar vale vehiculo: XYZ-987")
        self.atender("sí")
        self.atender("Cementos del Norte")
        self.atender("sí")
        self.atender("Mantenimiento de planta")
        self.atender("sí")
        self.assertEqual(len(self.insertados), 1)
        self.assertEqual(self.insertados[0]["vehiculo"]["id"], 21)

    def test_vehiculo_ambiguo_pide_la_placa(self):
        self.candidatos = [{"id": 21, "marca": "Ford Ranger", "placas": "AAA"},
                           {"id": 22, "marca": "Ford F150", "placas": "BBB"}]
        respuesta = self.atender("solicitar vale vehiculo: Ford")
        self.assertIn("varios vehículos", respuesta.lower())
        self.assertIn("placa", respuesta.lower())
        self.assertEqual(self.estado["datos"]["espera"], "vehiculo")
        self.assertEqual(self.insertados, [])

    def test_sin_asignado_una_placa_valida_sirve(self):
        self.vehiculo = None
        self.candidatos = [{"id": 21, "marca": "Ford Ranger",
                            "placas": "XYZ-987"}]
        respuesta = self.atender("solicitar vale vehiculo: XYZ-987")
        self.assertIn("correcto", respuesta.lower())
        respuesta = self.atender("sí")
        self.assertIn("cliente", respuesta.lower())
        self.assertEqual(self.estado["datos"]["vehiculo"]["id"], 21)

    def test_vehiculo_desconocido_cae_al_asignado(self):
        respuesta = self.atender("solicitar vale vehiculo: NOPE-000")
        self.assertIn("Nissan NP300", respuesta)
        self.assertIn("cliente", respuesta.lower())
        self.assertEqual(self.estado["datos"]["vehiculo"], VEHICULO)

    # ── lo que no se guarda ─────────────────────────────────────────────────
    def test_sin_vehiculo_asignado_explica_y_no_guarda(self):
        self.vehiculo = None
        respuesta = self.atender("solicitar vale")
        self.assertIn("vehículo asignado", respuesta)
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa_vales_solicitud.PASO_ERROR)

    def test_vale_duplicado_del_vehiculo_hoy_no_guarda(self):
        self.hasta_resumen()
        self.previo = {"Id": 41, "IdSolicitante": 3,
                       "Descripcion": "Vale de gasolina"}
        respuesta = self.atender("sí")
        self.assertIn("ya tiene un vale registrado hoy", respuesta)
        self.assertIn("#41", respuesta)
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa_vales_solicitud.PASO_DUPLICADO)

    def test_solicitud_identica_pendiente_avisa(self):
        self.hasta_resumen()
        self.previo = {"Id": 42, "IdSolicitante": PERSONA["id"],
                       "Descripcion": "Mantenimiento de planta"}
        respuesta = self.atender("sí")
        self.assertIn("Ya tienes una solicitud pendiente hoy", respuesta)
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa_vales_solicitud.PASO_DUPLICADO)

    def test_varios_vales_no_guarda(self):
        respuesta = self.atender("solicitar vale de 1000")
        self.assertIn("no puedo pedir 2", respuesta)
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa_vales_solicitud.PASO_CAPTURA)

    def test_sin_saldo_no_guarda(self):
        self.hasta_resumen()
        self.saldo = 0.0
        respuesta = self.atender("sí")
        self.assertIn("No hay saldo disponible", respuesta)
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa_vales_solicitud.PASO_ERROR)

    def test_descripcion_corta_no_avanza(self):
        self.atender("solicitar vale")
        self.atender("sí")
        self.atender("Cementos del Norte")
        respuesta = self.atender("ok")
        self.assertIn("al menos 5 caracteres", respuesta)
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["datos"].get("descripcion"), None)

    def test_cliente_inexistente_no_avanza(self):
        self.atender("solicitar vale")
        self.atender("sí")
        respuesta = self.atender("Cliente Fantasma")
        self.assertIn("No encontré el cliente", respuesta)
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["datos"].get("cliente"), None)

    # ── lo que no entra ─────────────────────────────────────────────────────
    def test_desconocido_no_entra(self):
        respuesta = self.atender("solicitar vale", persona={})
        self.assertIsNone(respuesta)
        self.assertEqual(self.escritos, [])
        self.assertEqual(self.insertados, [])

    def test_grupo_no_entra(self):
        grupo = datos("solicitar vale")
        grupo["chat_id"] = "120363407857907731@g.us"
        self.assertIsNone(wa_vales_solicitud.atender(grupo, persona=PERSONA))
        self.assertEqual(self.escritos, [])

    def test_consulta_de_vales_no_abre_la_accion(self):
        self.assertIsNone(self.atender("mis vales pendientes"))
        self.assertIsNone(self.atender("¿cuántos vales tiene Héctor?"))
        self.assertEqual(self.escritos, [])
        self.assertEqual(self.insertados, [])

    def test_canal_apagado_no_abre_la_accion(self):
        original = wa_vales_solicitud._whatsapp_activo
        wa_vales_solicitud._whatsapp_activo = lambda: False
        try:
            self.assertIsNone(self.atender("solicitar vale"))
        finally:
            wa_vales_solicitud._whatsapp_activo = original
        self.assertEqual(self.escritos, [])
        self.assertEqual(self.insertados, [])

    def test_pide_reconoce_las_tres_formas(self):
        for texto in ("solicitar vale", "necesito un vale", "quiero vales"):
            self.assertTrue(wa_vales_solicitud.pide(texto), texto)
        for texto in ("mis vales", "vales pendientes", "cuántos vales tengo"):
            self.assertFalse(wa_vales_solicitud.pide(texto), texto)


if __name__ == "__main__":
    unittest.main(verbosity=2)
