"""
Pruebas de la IA de respaldo del bot de WhatsApp (wa_ia.py).

Lo que se vigila:

  · que la IA esté apagada por defecto (`wa_bot_ia` = 0) y que sin ApiKey o
    sin modelo no se llame al proveedor;
  · que con el interruptor prendido y credenciales responda y registre la
    pregunta con su respuesta;
  · que una IA caída, una respuesta vacía o una demora de más de `TIMEOUT_S`
    devuelvan `None` (el bot sigue con su fallback) y también queden
    registradas como `sin_respuesta`;
  · que lo privado no llegue al modelo ni a la tabla;
  · que a un desconocido no se le abra la IA;
  · que el prompt lleve nombre, puesto, permisos y las reglas de privacidad;
  · que `registrar_pregunta` recorte al ancho de las columnas y no lance.

El proveedor y la base se doblan: no hay red ni SQL Server.

    python -m unittest tests.test_wa_ia -v
"""
import os
import sys
import time
import unittest
import unittest.mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import eccsa_db  # noqa: E402
import wa_ia  # noqa: E402

YO = 7
ADMIN = 10           # Oscar: está en `wa_bot_admins` por omisión
PERSONA = {"id": YO, "nombre": "Ana Torres", "telefono": ""}
ADMINISTRADOR = {"id": ADMIN, "nombre": "Oscar Rivera", "telefono": ""}


class BaseFalsa:
    """`HUB_Config.wa_bot_ia` y la tabla `HUB_BotPreguntas`."""

    def __init__(self, activa="1"):
        self.activa = activa
        self.inserts = []
        self.commits = 0
        self.rollbacks = 0
        self.error = None


class CursorFalso:
    def __init__(self, base):
        self.base = base
        self.una = None

    def execute(self, sql, params=()):
        q = " ".join(str(sql).split()).upper()
        if self.base.error:
            raise self.base.error
        if "FROM HUB_CONFIG" in q:
            self.una = ((self.base.activa,) if self.base.activa is not None
                        else None)
        elif "INSERT INTO HUB_BOTPREGUNTAS" in q:
            self.base.inserts.append(tuple(params))
            self.una = None
        else:
            raise AssertionError(f"SQL inesperado: {q}")

    def fetchone(self):
        return self.una

    def fetchall(self):
        return []

    def close(self):
        pass


class ConexionFalsa:
    def __init__(self, base):
        self.base = base

    def cursor(self, *args, **kwargs):
        return CursorFalso(self.base)

    def commit(self):
        self.base.commits += 1

    def rollback(self):
        self.base.rollbacks += 1


class IaBase(unittest.TestCase):
    def setUp(self):
        self.base = BaseFalsa()
        self.conn = ConexionFalsa(self.base)
        wa_ia._cache_reset()
        self._cfg = unittest.mock.patch.object(
            eccsa_db, "get_ai_config",
            return_value={"provider": "google_gemini", "api_key": "llave",
                          "model": "gemini-3.5-flash-lite"}).start()
        self.addCleanup(unittest.mock.patch.stopall)
        self._timeout = wa_ia.TIMEOUT_S

    def tearDown(self):
        wa_ia.TIMEOUT_S = self._timeout
        wa_ia._cache_reset()


# ─── Disponibilidad ─────────────────────────────────────────────────────────

class Disponibilidad(IaBase):
    def test_apagada_por_defecto(self):
        self.base.activa = "0"
        self.assertFalse(wa_ia.disponible(self.conn))

    def test_sin_clave_no_esta_disponible(self):
        eccsa_db.get_ai_config.return_value = {
            "provider": "google_gemini", "api_key": "", "model": "m"}
        wa_ia._cache_reset()
        self.assertFalse(wa_ia.disponible(self.conn))

    def test_sin_modelo_no_esta_disponible(self):
        eccsa_db.get_ai_config.return_value = {
            "provider": "google_gemini", "api_key": "llave", "model": ""}
        wa_ia._cache_reset()
        self.assertFalse(wa_ia.disponible(self.conn))

    def test_otro_proveedor_no_esta_disponible(self):
        eccsa_db.get_ai_config.return_value = {
            "provider": "openai", "api_key": "llave", "model": "m"}
        wa_ia._cache_reset()
        self.assertFalse(wa_ia.disponible(self.conn))

    def test_prendida_con_credenciales(self):
        self.assertTrue(wa_ia.disponible(self.conn))


# ─── Responder ──────────────────────────────────────────────────────────────

class Responder(IaBase):
    def test_apagada_no_llama_al_modelo(self):
        self.base.activa = "0"
        with unittest.mock.patch.object(wa_ia, "_llamar",
                                        side_effect=AssertionError("no")):
            self.assertIsNone(wa_ia.responder("¿cómo van los reportes?",
                                             PERSONA, conn=self.conn))
        self.assertEqual(self.base.inserts, [])

    def test_desconocido_no_llama_al_modelo(self):
        with unittest.mock.patch.object(wa_ia, "_llamar",
                                        side_effect=AssertionError("no")):
            for persona in (None, {}, {"id": 0}, {"nombre": "Ana"}):
                self.assertIsNone(
                    wa_ia.responder("hola", persona, conn=self.conn))
        self.assertEqual(self.base.inserts, [])

    def test_privado_no_llega_al_modelo_ni_a_la_tabla(self):
        with unittest.mock.patch.object(wa_ia, "_llamar",
                                        side_effect=AssertionError("no")):
            self.assertIsNone(
                wa_ia.responder("¿cuánto gana Rosy?", PERSONA,
                                conn=self.conn))
        self.assertEqual(self.base.inserts, [])

    def test_responde_y_registra(self):
        llamadas = []

        def falso(texto, sistema, api_key, modelo, persona, contexto=None,
                  conn=None):
            llamadas.append((texto, sistema, api_key, modelo, persona))
            return "Tu último reporte es RS-1."

        with unittest.mock.patch.object(wa_ia, "_llamar", falso):
            r = wa_ia.responder("¿cuál es mi último reporte?", PERSONA,
                                conn=self.conn)

        self.assertEqual(r, "Tu último reporte es RS-1.")
        self.assertEqual(llamadas[0][2], "llave")
        self.assertEqual(llamadas[0][3], "gemini-3.5-flash-lite")
        self.assertEqual(llamadas[0][4], PERSONA)

        self.assertEqual(len(self.base.inserts), 1)
        chat, usuario, pregunta, respuesta, resuelta, fecha, modo = \
            self.base.inserts[0]
        self.assertIsNone(chat)          # sin teléfono: no hay chatId
        self.assertEqual(usuario, YO)
        self.assertIn("último reporte", pregunta)
        self.assertEqual(respuesta, "Tu último reporte es RS-1.")
        self.assertEqual(resuelta, 0)
        self.assertEqual(modo, "ia")
        self.assertIsNotNone(fecha)
        self.assertEqual(self.base.commits, 1)

    def test_ia_caida_devuelve_none_y_registra(self):
        with unittest.mock.patch.object(wa_ia, "_llamar",
                                        side_effect=RuntimeError("sin red")):
            self.assertIsNone(
                wa_ia.responder("¿quién lleva sistemas?", PERSONA,
                                conn=self.conn))
        self.assertEqual(len(self.base.inserts), 1)
        self.assertEqual(self.base.inserts[0][3], "")
        self.assertEqual(self.base.inserts[0][6], "sin_respuesta")

    def test_respuesta_vacia_devuelve_none(self):
        with unittest.mock.patch.object(wa_ia, "_llamar", lambda *a, **k: "  "):
            self.assertIsNone(wa_ia.responder("hola", PERSONA,
                                              conn=self.conn))
        self.assertEqual(self.base.inserts[0][6], "sin_respuesta")

    def test_timeout_devuelve_none(self):
        wa_ia.TIMEOUT_S = 0.05

        def lento(*args, **kwargs):
            time.sleep(0.4)
            return "tarde"

        with unittest.mock.patch.object(wa_ia, "_llamar", lento):
            inicio = time.monotonic()
            r = wa_ia.responder("¿cómo va todo?", PERSONA, conn=self.conn)
            transcurrido = time.monotonic() - inicio

        self.assertIsNone(r)
        self.assertLess(transcurrido, 0.35)
        self.assertEqual(self.base.inserts[0][6], "sin_respuesta")

    def test_el_contexto_llega_al_mensaje(self):
        mensaje = wa_ia._mensaje("¿y el vale?", [
            {"dir": "IN", "texto": "mis vales"},
            {"dir": "OUT", "texto": "No tienes vales pendientes."},
        ])
        self.assertIn("Conversacion reciente", mensaje)
        self.assertIn("Usuario: mis vales", mensaje)
        self.assertIn("Volt:", mensaje)
        self.assertIn("Pregunta: ¿y el vale?", mensaje)

    def test_contexto_texto_tambien_sirve(self):
        mensaje = wa_ia._mensaje("hola", "Usuario: mis vales / Volt: nada")
        self.assertIn("Usuario: mis vales", mensaje)


# ─── Prompt ─────────────────────────────────────────────────────────────────

class Prompt(IaBase):
    def test_lleva_las_reglas_de_privacidad(self):
        prompt = wa_ia.prompt_sistema(PERSONA, conn=self.conn)
        bajo = prompt.lower()
        self.assertIn("vida privada", bajo)
        self.assertIn("nunca inventes", bajo)
        self.assertIn("no esta ahi", bajo.replace("está", "esta"))
        self.assertIn("herramientas", bajo)
        self.assertIn("otras personas", bajo)

    def test_lleva_nombre_puesto_y_permisos(self):
        prompt = wa_ia.prompt_sistema(PERSONA, conn=self.conn)
        self.assertIn("Ana Torres", prompt)
        self.assertIn("Puesto:", prompt)
        self.assertIn("Permisos:", prompt)
        self.assertIn("solo sus propios datos", prompt)

    def test_administrador_lleva_sus_permisos(self):
        prompt = wa_ia.prompt_sistema(ADMINISTRADOR, conn=self.conn)
        self.assertIn("administracion del bot", prompt.lower())
        self.assertIn("ve vales de otras personas", prompt)
        self.assertIn("ve cotizaciones", prompt)

    def test_puesto_del_dict_manda(self):
        persona = dict(PERSONA, puesto="Ingeniería de campo")
        prompt = wa_ia.prompt_sistema(persona, conn=self.conn)
        self.assertIn("Ingeniería de campo", prompt)


# ─── Registro ───────────────────────────────────────────────────────────────

class Registro(IaBase):
    def test_registra_en_la_tabla(self):
        wa_ia.registrar_pregunta("¿qué pasa con el vale 12?", YO,
                                 "Sigue pendiente.", conn=self.conn,
                                 chat_id="5218123211516@c.us")
        self.assertEqual(len(self.base.inserts), 1)
        chat, usuario, pregunta, respuesta, resuelta, _fecha, modo = \
            self.base.inserts[0]
        self.assertEqual(chat, "5218123211516@c.us")
        self.assertEqual(usuario, YO)
        self.assertEqual(pregunta, "¿qué pasa con el vale 12?")
        self.assertEqual(respuesta, "Sigue pendiente.")
        self.assertEqual(resuelta, 0)
        self.assertEqual(modo, "ia")
        self.assertEqual(self.base.commits, 1)

    def test_resuelta_se_guarda(self):
        wa_ia.registrar_pregunta("hola", YO, "hola", resuelta=True,
                                 conn=self.conn)
        self.assertEqual(self.base.inserts[0][4], 1)

    def test_recorta_al_ancho_de_las_columnas(self):
        wa_ia.registrar_pregunta("p" * 5000, YO, "r" * 5000, conn=self.conn)
        pregunta, respuesta = self.base.inserts[0][2], self.base.inserts[0][3]
        self.assertEqual(len(pregunta), 1000)
        self.assertEqual(len(respuesta), 2000)
        self.assertLessEqual(len(self.base.inserts[0][6]), 20)

    def test_pregunta_vacia_no_inserta(self):
        wa_ia.registrar_pregunta("   ", YO, "x", conn=self.conn)
        self.assertEqual(self.base.inserts, [])

    def test_id_invalido_no_rompe(self):
        wa_ia.registrar_pregunta("hola", "x", "hola", conn=self.conn)
        self.assertIsNone(self.base.inserts[0][1])

    def test_base_caida_no_lanza(self):
        self.base.error = RuntimeError("sin SQL Server")
        self.assertIsNone(
            wa_ia.registrar_pregunta("hola", YO, "hola", conn=self.conn))
        self.assertEqual(self.base.rollbacks, 1)


if __name__ == "__main__":
    unittest.main()
