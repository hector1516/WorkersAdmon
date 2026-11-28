"""
Pruebas del respaldo de IA en OpenRouter (wa_openrouter.py).

No se llama a la red: `_pedir` se sustituye. Se vigila que:

  · sin clave o apagado no esté disponible;
  · use `openrouter/free` por omisión;
  · un fallo deje el proveedor en pausa y no se reintente en cada mensaje;
  · `wa_redaccion.mejorar` caiga al respaldo cuando Gemini falla.

    python -m unittest tests.test_wa_openrouter -v
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_openrouter  # noqa: E402


class CursorFalso:
    def __init__(self, filas):
        self.filas = filas

    def execute(self, sql, params=None):
        return None

    def fetchall(self):
        return self.filas

    def close(self):
        return None


class ConexionFalsa:
    def __init__(self, filas):
        self.filas = filas

    def cursor(self):
        return CursorFalso(self.filas)


class OpenRouterBase(unittest.TestCase):
    def setUp(self):
        self._cache = (wa_openrouter._cache["ts"], wa_openrouter._cache["valor"])
        self._pausa = wa_openrouter._sin_openrouter_hasta
        self._pedir = wa_openrouter._pedir
        wa_openrouter._cache["ts"] = 0.0
        wa_openrouter._cache["valor"] = None
        wa_openrouter._sin_openrouter_hasta = 0.0

    def tearDown(self):
        wa_openrouter._pedir = self._pedir
        wa_openrouter._cache["ts"], wa_openrouter._cache["valor"] = self._cache
        wa_openrouter._sin_openrouter_hasta = self._pausa

    def config(self, **valores):
        filas = [(k, v) for k, v in valores.items()]
        return ConexionFalsa(filas)


class Disponible(OpenRouterBase):
    def test_sin_clave_no_esta_disponible(self):
        conn = self.config(openrouter_activo="1")
        self.assertFalse(wa_openrouter.disponible(conn))

    def test_apagado_no_esta_disponible(self):
        conn = self.config(openrouter_activo="0", openrouter_api_key="x")
        self.assertFalse(wa_openrouter.disponible(conn))

    def test_con_clave_si(self):
        conn = self.config(openrouter_activo="1", openrouter_api_key="x")
        self.assertTrue(wa_openrouter.disponible(conn))


class Responder(OpenRouterBase):
    def setUp(self):
        super().setUp()
        self.conn = self.config(openrouter_activo="1",
                                openrouter_api_key="clave",
                                openrouter_model="openrouter/free")
        self.cuerpo = None

        def pedir(cuerpo, clave, timeout):
            self.cuerpo = cuerpo
            return {"model": "nvidia/nemotron-3.5-lightning:free",
                    "choices": [{"message": {"content": "Hola."}}]}

        wa_openrouter._pedir = pedir

    def test_usa_openrouter_free_por_omision(self):
        texto = wa_openrouter.responder("Sistema", "Hola", conn=self.conn)
        self.assertEqual(texto, "Hola.")
        self.assertEqual(self.cuerpo["model"], "openrouter/free")
        self.assertEqual(self.cuerpo["messages"][0]["role"], "system")

    def test_un_fallo_pausa_el_proveedor(self):
        def falla(cuerpo, clave, timeout):
            raise RuntimeError("sin cuota")

        wa_openrouter._pedir = falla
        with self.assertRaises(wa_openrouter.OpenRouterError):
            wa_openrouter.responder("Sistema", "Hola", conn=self.conn)
        llamadas = []
        wa_openrouter._pedir = lambda *a, **k: llamadas.append(1)
        with self.assertRaises(wa_openrouter.OpenRouterError):
            wa_openrouter.responder("Sistema", "Hola", conn=self.conn)
        self.assertEqual(llamadas, [])


class RedaccionConRespaldo(unittest.TestCase):
    def test_cae_al_respaldo_si_gemini_falla(self):
        import wa_redaccion
        original = wa_redaccion._llamar
        original_respaldo = wa_redaccion._respaldar
        wa_redaccion._sin_ia_hasta = 0.0
        wa_redaccion._llamar = lambda *a, **k: (_ for _ in ()).throw(
            TimeoutError("tarde"))
        wa_redaccion._respaldar = lambda texto, kb=None: "Texto del respaldo."
        try:
            texto = ("Tu vale de 500 pesos quedo pendiente de aprobacion "
                     "y te aviso cuando este listo para usarlo.")
            self.assertEqual(wa_redaccion.mejorar(texto, kb_ia()),
                             "Texto del respaldo.")
        finally:
            wa_redaccion._llamar = original
            wa_redaccion._respaldar = original_respaldo
            wa_redaccion._sin_ia_hasta = 0.0


def kb_ia():
    return {"wa_bot_ia": "1", "ai_provider": "google_gemini",
            "ai_api_key": "k", "ai_model": "gemini-flash"}


if __name__ == "__main__":
    unittest.main(verbosity=2)
