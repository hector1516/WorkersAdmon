"""
Pruebas de la lectura del odómetro con IA (wa_ocr.extraer_odometro).

Lo que se vigila:

  · que «ODOMETRO=<numero>» se convierta en entero aunque traiga puntos,
    comas o «km»;
  · que un número fuera de rango (100 a 2,000,000) devuelva None;
  · que sin clave, con el tope diario alcanzado o con una foto ilegible
    devuelva None y nunca lance;
  · que la llamada a la IA pase por el contador `wa_ia_uso` igual que los
    tickets;
  · que la función de tickets (`extraer`) siga intacta.

Ni Gemini ni PIL se llaman de verdad: se doblan los módulos.

    python -m unittest tests.test_wa_ocr -v
"""
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_ia_uso  # noqa: E402
import wa_ocr  # noqa: E402


class RespuestaFalsa:
    def __init__(self, texto):
        self.text = texto


class GeneradorFalso:
    """Sustituye a genai.GenerativeModel: guarda el prompt y devuelve texto."""

    def __init__(self, texto, fallar=False):
        self.texto = texto
        self.fallar = fallar
        self.prompts = []

    def generate_content(self, partes):
        self.prompts.append(partes[0])
        if self.fallar:
            raise RuntimeError("la IA falló")
        return RespuestaFalsa(self.texto)


class ImagenFalsa:
    @staticmethod
    def open(fuente):
        if str(fuente).endswith("rota.jpg"):
            raise IOError("no es una imagen")
        return "imagen"


class OdometroOcrTest(unittest.TestCase):
    def setUp(self):
        self.registros = []
        self.puede = True
        self.api_key = "clave-de-prueba"
        self._guardados = []
        self.doblar(wa_ocr, "_config",
                    lambda: (self.api_key, "gemini-3.5-flash-lite"))
        self.doblar(wa_ia_uso, "puede", lambda conn=None: self.puede)
        self.doblar(wa_ia_uso, "registrar", self._registrar)
        self._modulos = {}
        self.generador = None
        self._instalar_ia("ODOMETRO=179679")

    def tearDown(self):
        for obj, nombre, original in reversed(self._guardados):
            setattr(obj, nombre, original)
        for nombre, original in self._modulos.items():
            if original is None:
                sys.modules.pop(nombre, None)
            else:
                sys.modules[nombre] = original

    def doblar(self, obj, nombre, valor):
        self._guardados.append((obj, nombre, getattr(obj, nombre)))
        setattr(obj, nombre, valor)

    def _registrar(self, proveedor, motivo="", id_usuario=None, ok=True,
                   conn=None):
        self.registros.append((proveedor, motivo))
        return True

    def _instalar_ia(self, texto, fallar=False):
        self.generador = GeneradorFalso(texto, fallar=fallar)
        genai = types.ModuleType("google.generativeai")
        genai.configure = lambda **kwargs: None
        genai.GenerativeModel = lambda modelo: self.generador

        google = types.ModuleType("google")
        google.generativeai = genai
        pil = types.ModuleType("PIL")
        pil.Image = ImagenFalsa

        for nombre, modulo in (("google", google),
                               ("google.generativeai", genai),
                               ("PIL", pil), ("PIL.Image", ImagenFalsa)):
            if nombre not in self._modulos:
                self._modulos[nombre] = sys.modules.get(nombre)
            sys.modules[nombre] = modulo

    # ── lectura válida ──────────────────────────────────────────────────────
    def test_lee_el_numero_simple(self):
        self.assertEqual(wa_ocr.extraer_odometro(b"foto"), 179679)
        self.assertIn("ODOMETRO=", self.generador.prompts[0])
        self.assertIn("sin puntos", self.generador.prompts[0])

    def test_tolera_puntos_comas_y_km(self):
        for texto, esperado in (
                ("ODOMETRO=179.679", 179679),
                ("ODOMETRO=179,679", 179679),
                ("ODOMETRO=179679 km", 179679),
                ("ODOMETRO = 179 679", 179679),
                ("odometro=179679", 179679),
        ):
            self._instalar_ia(texto)
            self.assertEqual(wa_ocr.extraer_odometro(b"foto"), esperado, texto)

    def test_descarta_decimales(self):
        self._instalar_ia("ODOMETRO=179679.5 km")
        self.assertEqual(wa_ocr.extraer_odometro(b"foto"), 179679)

    def test_respaldo_con_un_solo_numero(self):
        self._instalar_ia("El tablero marca 179,679 kilómetros.")
        self.assertEqual(wa_ocr.extraer_odometro(b"foto"), 179679)

    def test_limites_del_rango(self):
        self.assertEqual(wa_ocr._limpiar_odometro("100"), 100)
        self.assertEqual(wa_ocr._limpiar_odometro("2000000"), 2000000)
        self.assertIsNone(wa_ocr._limpiar_odometro("99"))
        self.assertIsNone(wa_ocr._limpiar_odometro("2000001"))
        self.assertIsNone(wa_ocr._limpiar_odometro("0"))
        self.assertIsNone(wa_ocr._limpiar_odometro(""))

    # ── lo que devuelve None ────────────────────────────────────────────────
    def test_sin_clave_no_llama_a_la_ia(self):
        self.api_key = ""
        self.assertIsNone(wa_ocr.extraer_odometro(b"foto"))
        self.assertEqual(self.generador.prompts, [])
        self.assertEqual(self.registros, [])

    def test_tope_diario_alcanzado_no_llama_a_la_ia(self):
        self.puede = False
        self.assertIsNone(wa_ocr.extraer_odometro(b"foto"))
        self.assertEqual(self.generador.prompts, [])
        self.assertEqual(self.registros, [])

    def test_pasa_por_el_contador_de_ia(self):
        wa_ocr.extraer_odometro(b"foto")
        self.assertEqual(self.registros, [("gemini", "ocr")])

    def test_numero_ilegible_devuelve_none(self):
        self._instalar_ia("ODOMETRO=0")
        self.assertIsNone(wa_ocr.extraer_odometro(b"foto"))
        self._instalar_ia("No se puede leer el tablero")
        self.assertIsNone(wa_ocr.extraer_odometro(b"foto"))

    def test_ia_que_falla_no_lanza(self):
        self._instalar_ia("ODOMETRO=179679", fallar=True)
        self.assertIsNone(wa_ocr.extraer_odometro(b"foto"))

    def test_foto_ilegible_no_lanza(self):
        self.assertIsNone(wa_ocr.extraer_odometro("foto_rota.jpg"))

    def test_ruta_local_se_pasa_a_pil(self):
        self.assertEqual(wa_ocr.extraer_odometro("tablero.jpg"), 179679)

    # ── el ticket de siempre sigue igual ────────────────────────────────────
    def test_extraer_de_tickets_no_cambio(self):
        self._instalar_ia("FOLIO=1234567890 ESTACION=OxxoGas Centro")
        self.assertEqual(wa_ocr.extraer(b"foto"),
                         {"folio": "1234567890",
                          "estacion": "OxxoGas Centro"})
        self.assertIn("FOLIO=", self.generador.prompts[0])
        self.assertNotIn("ODOMETRO=", self.generador.prompts[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
