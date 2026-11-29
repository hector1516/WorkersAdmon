"""
Pruebas de las acciones del bot de WhatsApp que escriben en Field
(wa_acciones.py, fase 5).

Lo que se vigila:

  · que la conversación pida la foto cuando falta y el folio cuando falta;
  · que el resumen se muestre y solo con «sí» se inserte;
  · que el `IdUsuario` sea el de quien escribe (resuelto por teléfono);
  · que «no» cancele sin insertar;
  · que un folio ya registrado hoy no se duplique;
  · que el vale abierto del vehículo se proponga y solo se vincule con «sí»;
  · que «reintentar» vuelva a leer la MISMA foto guardada;
  · que un desconocido nunca entre;
  · que un adjunto de más de 10 MB o que no es imagen se rechace.

La base, el insertador y los efectos se doblan: no se toca SQL Server, no se
inserta un ticket real y no sale ningún aviso.

    python -m unittest tests.test_wa_acciones -v
"""
import os
import sys
import tempfile
import unittest
import uuid
from datetime import datetime

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_acciones  # noqa: E402

CHAT = "528111111111@c.us"
PERSONA = {"id": 7, "nombre": "Daniel Perez", "telefono": "528111111111"}
VEHICULO = {"id": 9, "marca": "Nissan NP300", "placas": "ABC-123"}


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


def datos(texto=None, tipo="text"):
    return {"chat_id": CHAT, "telefono": PERSONA["telefono"],
            "texto": texto, "tipo": tipo}


class AccionesWa(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wa_acciones_")
        self.estado = None
        self.escritos = []
        self.insertados = []
        self.previo = None
        self.vehiculo = dict(VEHICULO)
        self.vale = None
        self.vale_abierto = None
        self.conexion = ConexionFalsa()
        self._guardados = []
        self.doblar(wa_acciones, "_conexion", lambda: self.conexion)
        self.doblar(wa_acciones, "_leer_estado", self._leer_estado)
        self.doblar(wa_acciones, "_escribir_estado", self._escribir_estado)
        self.doblar(wa_acciones, "_vehiculo",
                    lambda id_usuario, conn=None: self.vehiculo)
        self.doblar(wa_acciones, "_vale_db",
                    lambda vale_id, conn=None: self.vale)
        self.doblar(wa_acciones, "_vale_abierto",
                    lambda id_vehiculo, conn=None: self.vale_abierto)
        self.doblar(wa_acciones, "_ocr", lambda ruta: {})
        self.doblar(wa_acciones, "_folio_hoy",
                    lambda folio, id_usuario, conn=None: self.previo)
        self.doblar(wa_acciones, "_marcar_usado", lambda *a, **k: True)
        self.doblar(wa_acciones, "_avisar", lambda *a, **k: None)
        self.doblar(wa_acciones, "registrar_ticket", self._insertar)

    def tearDown(self):
        for obj, nombre, original in reversed(self._guardados):
            setattr(obj, nombre, original)
        for nombre in os.listdir(self.dir):
            try:
                os.remove(os.path.join(self.dir, nombre))
            except OSError:
                pass
        try:
            os.rmdir(self.dir)
        except OSError:
            pass

    def doblar(self, obj, nombre, valor):
        self._guardados.append((obj, nombre, getattr(obj, nombre)))
        setattr(obj, nombre, valor)

    # ── dobles ──────────────────────────────────────────────────────────────
    def _leer_estado(self, chat_id, conn=None):
        """Como el real: una fila final deja el chat sin acción en curso."""
        if not self.estado:
            return None
        if self.estado.get("paso") in wa_acciones.FINALES:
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

    def _insertar(self, cur, **kwargs):
        self.insertados.append(kwargs)
        return True, {"id": 55, "folio": kwargs.get("folio"),
                      "estacion": kwargs.get("estacion")}

    # ── utilidades ──────────────────────────────────────────────────────────
    def foto(self, mime="image/jpeg", contenido=b"\xff\xd8\xff\xe0foto"):
        ruta = os.path.join(self.dir, uuid.uuid4().hex + ".jpg")
        with open(ruta, "wb") as archivo:
            archivo.write(contenido)
        return {"id": 3, "ruta": ruta, "mime": mime,
                "nombre": "ticket.jpg", "bytes": len(contenido)}

    def atender(self, texto=None, adjunto=None, persona=PERSONA, tipo="text"):
        return wa_acciones.atender(datos(texto, tipo), persona=persona,
                                   adjunto=adjunto)

    def hasta_resumen(self):
        """Recorre foto -> folio -> estación y devuelve el resumen."""
        self.atender("registrar ticket")
        self.atender("folio 12345", adjunto=self.foto(), tipo="image")
        return self.atender("PEMEX Constitución")

    # ── foto y folio ────────────────────────────────────────────────────────
    def test_pide_foto_si_falta(self):
        respuesta = self.atender("registrar ticket")
        self.assertIn("foto", respuesta.lower())
        self.assertEqual(self.estado["paso"], wa_acciones.PASO_FOTO)
        self.assertEqual(self.insertados, [])

    def test_pide_folio_cuando_solo_llego_la_foto(self):
        respuesta = self.atender(adjunto=self.foto(), tipo="image")
        self.assertIn("folio", respuesta.lower())
        self.assertEqual(self.estado["paso"], wa_acciones.PASO_FOLIO)
        self.assertIn("ruta", self.estado["datos"]["adjunto"])

    def test_pide_estacion_y_muestra_el_resumen(self):
        respuesta = self.hasta_resumen()
        self.assertIn("Folio: 12345", respuesta)
        self.assertIn("Estación: PEMEX Constitución", respuesta)
        self.assertIn("Nissan NP300", respuesta)
        self.assertIn("sí", respuesta.lower())
        self.assertEqual(self.estado["paso"], wa_acciones.PASO_CONFIRMAR)
        self.assertEqual(self.insertados, [])

    def test_sin_confirmacion_no_inserta(self):
        self.hasta_resumen()
        respuesta = self.atender("espera")
        self.assertIn("sí", respuesta.lower())
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa_acciones.PASO_CONFIRMAR)

    # ── confirmación ────────────────────────────────────────────────────────
    def test_confirma_inserta_con_el_idusuario_de_quien_escribe(self):
        self.hasta_resumen()
        respuesta = self.atender("sí")
        self.assertEqual(len(self.insertados), 1)
        enviado = self.insertados[0]
        self.assertEqual(enviado["id_usuario"], PERSONA["id"])
        self.assertEqual(enviado["folio"], "12345")
        self.assertEqual(enviado["estacion"], "PEMEX Constitución")
        self.assertEqual(enviado["id_vehiculo"], VEHICULO["id"])
        self.assertTrue(enviado["imagen"].startswith(b"\xff\xd8\xff"))
        self.assertIn("#55", respuesta)
        self.assertEqual(self.estado["paso"], wa_acciones.PASO_HECHO)
        self.assertEqual(self.conexion.commits, 1)

    def test_cancela_no_inserta(self):
        self.hasta_resumen()
        respuesta = self.atender("no")
        self.assertIn("Cancelé", respuesta)
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa_acciones.PASO_CANCELADO)

    def test_cancelar_a_mitad_del_flujo_tambien_sirve(self):
        self.atender("registrar ticket")
        respuesta = self.atender("cancelar")
        self.assertIn("Cancelé", respuesta)
        self.assertEqual(self.estado["paso"], wa_acciones.PASO_CANCELADO)

    def test_folio_duplicado_hoy_no_inserta(self):
        self.hasta_resumen()
        self.previo = {"Id": 41, "Estacion": "PEMEX Norte",
                       "FechaRegistro": datetime(2026, 11, 28, 9, 15)}
        respuesta = self.atender("sí")
        self.assertIn("ya está registrado", respuesta)
        self.assertIn("#41", respuesta)
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa_acciones.PASO_DUPLICADO)

    def test_sin_vehiculo_explica_y_no_guarda(self):
        self.vehiculo = None
        respuesta = self.hasta_resumen()
        self.assertIn("vehículo asignado", respuesta)
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.estado["paso"], wa_acciones.PASO_ERROR)

    def test_vale_inexistente_explica_y_no_guarda(self):
        self.atender("registrar ticket")
        self.atender("folio 12345 vale 88", adjunto=self.foto(), tipo="image")
        respuesta = self.atender("PEMEX Constitución")
        self.assertIn("El vale #88 no existe", respuesta)
        self.assertEqual(self.insertados, [])

    def test_vale_de_otro_vehiculo_no_se_usa(self):
        self.vale = {"Id": 88, "IdAutomovil": 12, "IdCliente": "C1",
                     "Descripcion": "Gasolina", "Estatus": "GENERADO",
                     "IdTicketCierre": None}
        self.atender("registrar ticket")
        self.atender("folio 12345 vale 88", adjunto=self.foto(), tipo="image")
        respuesta = self.atender("PEMEX Constitución")
        self.assertIn("otro vehículo", respuesta)
        self.assertEqual(self.insertados, [])

    # ── vale abierto del vehículo ───────────────────────────────────────────
    def _vale_abierto(self):
        return {"Id": 12, "IdAutomovil": VEHICULO["id"], "IdCliente": "C1",
                "MontoUnit": 500, "FechaSolicitud": datetime(2026, 11, 26),
                "Estatus": "GENERADO"}

    def test_propone_el_vale_abierto_en_el_resumen(self):
        self.vale_abierto = self._vale_abierto()
        respuesta = self.hasta_resumen()
        self.assertIn("Vale: #12", respuesta)
        self.assertIn("$500.00", respuesta)
        self.assertIn("26 nov 2026", respuesta)
        self.assertIn("se vincula", respuesta)
        self.assertEqual(self.insertados, [])

    def test_solo_con_si_se_vincula_el_vale_propuesto(self):
        self.vale_abierto = self._vale_abierto()
        self.hasta_resumen()
        self.assertEqual(self.insertados, [])
        self.atender("sí")
        self.assertEqual(len(self.insertados), 1)
        self.assertEqual(self.insertados[0]["id_solicitud_vale"], 12)

    def test_sin_vale_abierto_no_propone_ninguno(self):
        respuesta = self.hasta_resumen()
        self.assertNotIn("Vale: #", respuesta)
        self.atender("sí")
        self.assertIsNone(self.insertados[0]["id_solicitud_vale"])

    def test_un_vale_dictado_manda_sobre_el_propuesto(self):
        self.vale_abierto = self._vale_abierto()
        self.vale = {"Id": 88, "IdAutomovil": VEHICULO["id"], "IdCliente": "C1",
                     "Descripcion": "Gasolina", "Estatus": "GENERADO",
                     "IdTicketCierre": None}
        self.atender("registrar ticket")
        self.atender("folio 12345 vale 88", adjunto=self.foto(), tipo="image")
        respuesta = self.atender("PEMEX Constitución")
        self.assertIn("Vale: #88", respuesta)
        self.assertNotIn("Vale: #12", respuesta)
        self.atender("sí")
        self.assertEqual(self.insertados[0]["id_solicitud_vale"], 88)

    # ── reintentar la lectura de la misma foto ──────────────────────────────
    def test_reintentar_vuelve_a_leer_la_misma_foto(self):
        lecturas = iter(({}, {"folio": "9876543210",
                              "estacion": "OxxoGas Central"}))
        self.doblar(wa_acciones, "_ocr", lambda ruta: next(lecturas, {}))
        self.atender(adjunto=self.foto(), tipo="image")
        ruta = self.estado["datos"]["adjunto"]["ruta"]
        self.assertEqual(self.estado["paso"], wa_acciones.PASO_FOLIO)
        respuesta = self.atender("reintentar")
        self.assertIn("Folio: 9876543210", respuesta)
        self.assertIn("Estación: OxxoGas Central", respuesta)
        self.assertEqual(self.estado["paso"], wa_acciones.PASO_CONFIRMAR)
        self.assertEqual(self.estado["datos"]["adjunto"]["ruta"], ruta)

    def test_reintentar_fallido_sigue_pidiendo_el_folio(self):
        self.atender(adjunto=self.foto(), tipo="image")
        respuesta = self.atender("reintentar")
        self.assertIn("No pude leer el folio", respuesta)
        self.assertEqual(self.estado["paso"], wa_acciones.PASO_FOLIO)

    def test_reintentar_sin_foto_guardada_pide_la_foto(self):
        self.atender("registrar ticket")
        respuesta = self.atender("reintentar")
        self.assertIn("Mándamela de nuevo", respuesta)
        self.assertEqual(self.estado["paso"], wa_acciones.PASO_FOTO)

    # ── lo que no entra ─────────────────────────────────────────────────────
    def test_desconocido_no_entra(self):
        respuesta = self.atender("registrar ticket", persona={})
        self.assertIsNone(respuesta)
        self.assertEqual(self.escritos, [])
        self.assertEqual(self.insertados, [])

    def test_desconocido_con_foto_tampoco(self):
        respuesta = self.atender(adjunto=self.foto(), persona={}, tipo="image")
        self.assertIsNone(respuesta)
        self.assertEqual(self.insertados, [])

    def test_consulta_de_tickets_no_abre_la_accion(self):
        self.assertIsNone(self.atender("mis tickets"))
        self.assertEqual(self.escritos, [])

    def test_grupo_no_entra(self):
        grupo = datos("registrar ticket")
        grupo["chat_id"] = "120363407857907731@g.us"
        self.assertIsNone(wa_acciones.atender(grupo, persona=PERSONA))
        self.assertEqual(self.escritos, [])

    # ── adjuntos ────────────────────────────────────────────────────────────
    def test_adjunto_grande_se_rechaza(self):
        respuesta = self.atender(adjunto={"error": "grande"}, tipo="image")
        self.assertIn("10 MB", respuesta)
        self.assertEqual(self.escritos, [])
        self.assertEqual(self.insertados, [])

    def test_documento_que_no_es_imagen_se_rechaza(self):
        adjunto = {"id": 4, "ruta": "/tmp/x.pdf", "mime": "application/pdf",
                   "nombre": "ticket.pdf", "bytes": 1200}
        respuesta = self.atender("registrar ticket", adjunto=adjunto,
                                 tipo="document")
        self.assertIn("JPG o PNG", respuesta)
        self.assertEqual(self.insertados, [])
        # Un PDF sin relación con un ticket no abre la acción.
        self.assertIsNone(self.atender(adjunto=adjunto, tipo="document"))

    def test_adjunto_que_pasa_del_limite_se_ve_en_el_modulo(self):
        """El tope vive en `wa_adjuntos.MAX_BYTES` y es de 10 MB."""
        import wa_adjuntos
        self.assertEqual(wa_adjuntos.MAX_BYTES, 10 * 1024 * 1024)


class WebhookUsaLaAccion(unittest.TestCase):
    """
    El webhook pregunta primero a la acción y, si no hay acción, al bot.

    Los módulos se cambian en `sys.modules` (igual que en test_wa_webhook con
    el LID): no se toca SQL Server ni se descarga nada de OpenWA.
    """

    def setUp(self):
        import types
        self.previos = {nombre: sys.modules.get(nombre)
                        for nombre in ("wa_acciones", "wa_adjuntos", "wa_bot")}

        self.llamadas = {"atender": [], "descargas": [], "bot": []}
        self.persona = {"id": 7, "nombre": "Daniel"}
        self.respuesta_accion = "RESPUESTA ACCION"

        falso = types.ModuleType("wa_acciones")
        falso.persona = lambda telefono: self.persona

        def atender(datos, persona=None, adjunto=None):
            self.llamadas["atender"].append((datos, persona, adjunto))
            return self.respuesta_accion

        falso.atender = atender
        falso.cancelar = lambda chat_id: self.llamadas.setdefault(
            "cancelar", []).append(chat_id)
        adjuntos = types.ModuleType("wa_adjuntos")

        def recibir(datos, usuario):
            self.llamadas["descargas"].append((datos, usuario))
            return {"id": 3, "ruta": "/tmp/x.jpg", "mime": "image/jpeg",
                    "nombre": "ticket.jpg", "bytes": 10}

        adjuntos.recibir = recibir
        bot = types.ModuleType("wa_bot")

        def responder(chat_id, telefono, texto):
            self.llamadas["bot"].append((chat_id, telefono, texto))
            return "RESPUESTA BOT"

        bot.responder = responder
        bot.pide_otra_consulta = lambda texto: False
        sys.modules.update({"wa_acciones": falso, "wa_adjuntos": adjuntos,
                            "wa_bot": bot})

    def tearDown(self):
        for nombre, previo in self.previos.items():
            if previo is None:
                sys.modules.pop(nombre, None)
            else:
                sys.modules[nombre] = previo

    def test_la_accion_contesta_y_no_llega_al_bot(self):
        from panel import wa_webhook
        cuerpo = {"chat_id": CHAT, "telefono": PERSONA["telefono"],
                  "texto": "registrar ticket", "tipo": "image"}
        texto, origen = wa_webhook._respuesta(cuerpo)
        self.assertEqual(texto, "RESPUESTA ACCION")
        self.assertEqual(origen, "accion")
        self.assertEqual(self.llamadas["bot"], [])
        self.assertEqual(len(self.llamadas["descargas"]), 1)
        datos, persona, adjunto = self.llamadas["atender"][0]
        self.assertEqual(persona["id"], PERSONA["id"])
        self.assertEqual(adjunto["mime"], "image/jpeg")

    def test_sin_accion_cae_en_las_reglas_del_bot(self):
        from panel import wa_webhook
        self.respuesta_accion = None
        cuerpo = {"chat_id": CHAT, "telefono": PERSONA["telefono"],
                  "texto": "hola", "tipo": "text"}
        texto, origen = wa_webhook._respuesta(cuerpo)
        self.assertEqual(texto, "RESPUESTA BOT")
        self.assertEqual(origen, "bot")
        self.assertEqual(self.llamadas["descargas"], [])

    def test_otra_consulta_cancela_la_accion(self):
        from panel import wa_webhook
        sys.modules["wa_bot"].pide_otra_consulta = (
            lambda texto: texto == "busca el manual del PLC")
        cuerpo = {"chat_id": CHAT, "telefono": PERSONA["telefono"],
                  "texto": "busca el manual del PLC", "tipo": "text"}
        texto, origen = wa_webhook._respuesta(cuerpo)
        self.assertEqual(texto, "RESPUESTA BOT")
        self.assertEqual(origen, "bot")
        self.assertEqual(self.llamadas["cancelar"], [CHAT])
        self.assertEqual(self.llamadas["atender"], [])
        self.assertEqual(self.llamadas["descargas"], [])

    def test_desconocido_no_descarga_y_lo_atiende_el_bot(self):
        from panel import wa_webhook
        self.persona = None
        cuerpo = {"chat_id": CHAT, "telefono": "528100000000",
                  "texto": "hola", "tipo": "image"}
        texto, origen = wa_webhook._respuesta(cuerpo)
        self.assertEqual(texto, "RESPUESTA BOT")
        self.assertEqual(origen, "bot")
        self.assertEqual(self.llamadas["descargas"], [])
        self.assertEqual(self.llamadas["atender"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)