"""
Pruebas de las remisiones por WhatsApp (wa_remisiones.py).

Lo que se vigila:

  · que la consulta por folio muestre encabezado, partidas y firma;
  · que la consulta por cotización liste sus remisiones;
  · que el alta pida folio y partidas, muestre el resumen y solo con «sí»
    inserte, con el mismo encabezado y las mismas partidas que Admon;
  · que una cotización bloqueada o inexistente no guarde nada;
  · que el encabezado se pueda corregir con etiquetas antes de confirmar;
  · que «no» cancele sin insertar;
  · que un desconocido y un grupo nunca entren.

La base y el insertador se doblan: no se toca SQL Server y no se crea una
remisión real.

    python -m unittest tests.test_wa_remisiones -v
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_remisiones  # noqa: E402

CHAT = "528111111111@c.us"
PERSONA = {"id": 7, "nombre": "Daniel Perez", "telefono": "528111111111"}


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


class RemisionesWa(unittest.TestCase):
    def setUp(self):
        self.estado = None
        self.escritos = []
        self.insertados = []
        self.cm = {"IdCliente": "C001", "Contacto": "Juan Perez",
                   "Descripcion": "Material de obra", "Autor": "Ventas",
                   "Color": 0}
        self.remision = None
        self.lista = []
        self.partidas = []
        self.conexion = ConexionFalsa()
        self._guardados = []
        self.doblar(wa_remisiones, "_conexion", lambda: self.conexion)
        self.doblar(wa_remisiones, "_leer_estado", self._leer_estado)
        self.doblar(wa_remisiones, "_escribir_estado", self._escribir_estado)
        self.doblar(wa_remisiones, "_cm",
                    lambda folio, conn=None: dict(self.cm) if self.cm else None)
        self.doblar(wa_remisiones, "_remision_por_folio",
                    lambda folio, conn=None: self.remision)
        self.doblar(wa_remisiones, "_remisiones_de_cm",
                    lambda folio, conn=None: list(self.lista))
        self.doblar(wa_remisiones, "_partidas",
                    lambda id_remision, conn=None: list(self.partidas))
        self.doblar(wa_remisiones, "_insertar", self._insertar)
        self.doblar(wa_remisiones, "_whatsapp_activo", lambda: True)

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
        if self.estado.get("paso") in wa_remisiones.FINALES:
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

    def _insertar(self, folio_cm, encabezado, partidas, creado_por, conn):
        self.insertados.append({"folio_cm": folio_cm,
                                "encabezado": dict(encabezado),
                                "partidas": [dict(p) for p in partidas],
                                "creado_por": creado_por})
        return 77, "RM-CM00012-02"

    # ── utilidades ──────────────────────────────────────────────────────────
    def atender(self, texto=None, persona=PERSONA):
        return wa_remisiones.atender(datos(texto), persona=persona)

    def hasta_resumen(self):
        self.atender("crear remisión")
        self.atender("CM00012")
        return self.atender("4 tornillos 3/8\n2 cable THW 12")

    # ── intención ───────────────────────────────────────────────────────────
    def test_pide_reconoce_consulta_alta_y_firma(self):
        self.assertEqual(wa_remisiones.intencion("remisión RM-CM00012-01"),
                         "consulta")
        self.assertEqual(wa_remisiones.intencion("crear remisión"), "alta")
        self.assertEqual(
            wa_remisiones.intencion("crear remisión de la CM00012"), "alta")
        self.assertEqual(
            wa_remisiones.intencion("dónde firmo la remisión"), "firma")
        self.assertIsNone(wa_remisiones.intencion("mis vales"))

    def test_partidas_de_texto(self):
        partidas = wa_remisiones._partidas_de_texto(
            "4 tornillos 3/8; 2x cable THW 12\n3) cajas", permitir_sin_cantidad=True)
        self.assertEqual([p["cantidad"] for p in partidas], [4, 2, 3])
        self.assertEqual(partidas[0]["descripcion"], "tornillos 3/8")
        self.assertEqual(partidas[1]["descripcion"], "cable THW 12")
        self.assertEqual(partidas[2]["descripcion"], "cajas")

    def test_partidas_sin_cantidad_solo_al_capturar(self):
        self.assertEqual(
            wa_remisiones._partidas_de_texto("solo una descripcion"), [])
        self.assertEqual(
            wa_remisiones._partidas_de_texto("solo una descripcion",
                                             permitir_sin_cantidad=True)[0]
            ["cantidad"], 1)

    # ── consulta ────────────────────────────────────────────────────────────
    def test_consulta_por_folio_muestra_partidas_y_firma(self):
        self.remision = {
            "IdRemision": 5, "FolioRemision": "RM-CM00012-01",
            "FolioCotizacion": 12, "IdCliente": "C001",
            "Contacto": "Juan Perez", "Descripcion": "Material de obra",
            "FechaCreacion": None, "IdUsuarioAsignado": None, "Nombre": "",
            "Firmada": 0, "FechaFirma": None,
        }
        self.partidas = [
            {"Partida": 1, "Cantidad": 4, "Descripcion": "tornillos"},
            {"Partida": 2, "Cantidad": 2, "Descripcion": "cable"},
        ]
        respuesta = self.atender("remisión RM-CM00012-01")
        self.assertIn("RM-CM00012-01", respuesta)
        self.assertIn("C001", respuesta)
        self.assertIn("Partidas (2)", respuesta)
        self.assertIn("Sin firmar", respuesta)
        self.assertIn("field.ecc-sa.com.mx/remisiones", respuesta)
        self.assertIn("admon.ecc-sa.com.mx/cotizaciones/12", respuesta)
        self.assertEqual(self.insertados, [])

    def test_consulta_folio_inexistente(self):
        respuesta = self.atender("remisión RM-CM00099-01")
        self.assertIn("No encontré la remisión", respuesta)

    def test_consulta_por_cotizacion_lista(self):
        self.lista = [
            {"FolioRemision": "RM-CM00012-02", "IdCliente": "C001",
             "Contacto": "Juan", "FechaCreacion": None,
             "Firmada": 1, "FechaFirma": None, "Nombre": ""},
        ]
        respuesta = self.atender("remisiones de la CM00012")
        self.assertIn("Remisiones de la cotización CM00012", respuesta)
        self.assertIn("RM-CM00012-02", respuesta)
        self.assertIn("firmada", respuesta)

    def test_consulta_cotizacion_sin_remisiones_ofrece_crear(self):
        respuesta = self.atender("remisiones de la CM00012")
        self.assertIn("no tiene remisiones", respuesta)
        self.assertIn("crear remisión", respuesta)

    # ── alta ────────────────────────────────────────────────────────────────
    def test_alta_pide_folio_y_partidas(self):
        respuesta = self.atender("crear remisión")
        self.assertIn("cotización de materiales", respuesta)
        self.assertEqual(self.estado["datos"]["espera"], "folio")
        respuesta = self.atender("12")
        self.assertIn("partidas", respuesta.lower())
        self.assertEqual(self.estado["datos"]["folio_cm"], 12)
        self.assertEqual(self.insertados, [])

    def test_una_sola_frase_carga_la_cotizacion(self):
        respuesta = self.atender("crear remisión de la CM00012")
        self.assertIn("partidas", respuesta.lower())
        self.assertEqual(self.estado["datos"]["folio_cm"], 12)

    def test_resumen_y_confirmacion(self):
        respuesta = self.hasta_resumen()
        self.assertIn("Cotización: CM00012", respuesta)
        self.assertIn("Cliente: C001", respuesta)
        self.assertIn("Contacto: Juan Perez", respuesta)
        self.assertIn("Descripción: Material de obra", respuesta)
        self.assertIn("1. 4 × tornillos 3/8", respuesta)
        self.assertIn("2. 2 × cable THW 12", respuesta)
        self.assertIn("sí", respuesta.lower())
        self.assertEqual(self.estado["paso"], wa_remisiones.PASO_CONFIRMAR)
        self.assertEqual(self.insertados, [])

    def test_sin_confirmacion_no_inserta(self):
        self.hasta_resumen()
        respuesta = self.atender("espera")
        self.assertIn("sí", respuesta.lower())
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa_remisiones.PASO_CONFIRMAR)

    def test_confirma_inserta_como_admon(self):
        self.hasta_resumen()
        respuesta = self.atender("sí")
        self.assertEqual(len(self.insertados), 1)
        enviado = self.insertados[0]
        self.assertEqual(enviado["folio_cm"], 12)
        self.assertEqual(enviado["encabezado"], {
            "IdCliente": "C001", "Contacto": "Juan Perez",
            "Descripcion": "Material de obra", "Autor": "Ventas",
        })
        self.assertEqual(enviado["partidas"], [
            {"cantidad": 4, "descripcion": "tornillos 3/8"},
            {"cantidad": 2, "descripcion": "cable THW 12"},
        ])
        self.assertEqual(enviado["creado_por"], "Daniel Perez")
        self.assertIn("RM-CM00012-02", respuesta)
        self.assertIn("admon.ecc-sa.com.mx/cotizaciones/12", respuesta)
        self.assertIn("field.ecc-sa.com.mx/remisiones", respuesta)
        self.assertEqual(self.estado["paso"], wa_remisiones.PASO_HECHO)

    def test_corrige_encabezado_antes_de_confirmar(self):
        self.hasta_resumen()
        respuesta = self.atender("contacto: María López, descripcion: Entrega")
        self.assertIn("Contacto: María López", respuesta)
        self.assertIn("Descripción: Entrega", respuesta)
        self.assertEqual(self.estado["paso"], wa_remisiones.PASO_CONFIRMAR)
        self.atender("sí")
        self.assertEqual(self.insertados[0]["encabezado"]["Contacto"],
                         "María López")
        self.assertEqual(self.insertados[0]["encabezado"]["Descripcion"],
                         "Entrega")

    def test_cancela_no_inserta(self):
        self.hasta_resumen()
        respuesta = self.atender("no")
        self.assertIn("Cancelé", respuesta)
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa_remisiones.PASO_CANCELADO)

    def test_cancelar_cierra_la_accion_sin_insertar(self):
        self.atender("crear remisión")
        self.assertTrue(wa_remisiones.cancelar(CHAT))
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa_remisiones.PASO_CANCELADO)
        self.assertFalse(wa_remisiones.cancelar(CHAT))

    # ── lo que no se guarda ─────────────────────────────────────────────────
    def test_cotizacion_inexistente_no_avanza(self):
        self.cm = None
        self.atender("crear remisión")
        respuesta = self.atender("CM00099")
        self.assertIn("No encontré la cotización CM00099", respuesta)
        self.assertEqual(self.estado["datos"]["espera"], "folio")
        self.assertEqual(self.insertados, [])

    def test_cotizacion_bloqueada_no_guarda(self):
        self.cm["Color"] = 1
        self.atender("crear remisión")
        respuesta = self.atender("CM00012")
        self.assertIn("bloqueada", respuesta)
        self.assertEqual(self.estado["paso"], wa_remisiones.PASO_ERROR)
        self.assertEqual(self.insertados, [])

    def test_partidas_invalidas_no_avanzan(self):
        self.atender("crear remisión")
        self.atender("CM00012")
        respuesta = self.atender("???")
        self.assertIn("No entendí las partidas", respuesta)
        self.assertEqual(self.estado["paso"], wa_remisiones.PASO_CAPTURA)
        self.assertEqual(self.insertados, [])

    # ── lo que no entra ─────────────────────────────────────────────────────
    def test_desconocido_no_entra(self):
        respuesta = self.atender("remisión RM-CM00012-01", persona={})
        self.assertIsNone(respuesta)
        self.assertEqual(self.escritos, [])

    def test_grupo_no_entra(self):
        grupo = datos("remisión RM-CM00012-01")
        grupo["chat_id"] = "120363407857907731@g.us"
        self.assertIsNone(wa_remisiones.atender(grupo, persona=PERSONA))
        self.assertEqual(self.escritos, [])

    def test_canal_apagado_no_entra(self):
        self.doblar(wa_remisiones, "_whatsapp_activo", lambda: False)
        self.assertIsNone(self.atender("remisión RM-CM00012-01"))
        self.assertEqual(self.escritos, [])

    def test_pide_no_confunde_otras_cosas(self):
        for texto in ("crear remisión", "remisión RM-CM00012-01",
                      "remisiones de la CM00012"):
            self.assertTrue(wa_remisiones.pide(texto), texto)
        for texto in ("mis vales", "busca el manual del PLC", "hola"):
            self.assertFalse(wa_remisiones.pide(texto), texto)


if __name__ == "__main__":
    unittest.main(verbosity=2)
