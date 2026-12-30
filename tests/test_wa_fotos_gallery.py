"""
Pruebas del worker de subida de fotos a photo-gallery (wa_fotos_gallery.py).

Lo que se vigila:

  · que «menu fotos» se entienda con acento, mayúsculas y espacios;
  · que el menú general («menú», «1», «ayuda») NO se robe;
  · que «menu fotos» abra el menú de galería sin iniciar una subida.

Sin SQL Server ni OpenWA: se doblan las dos funciones que salen afuera.

    python -m unittest tests.test_wa_fotos_gallery -v
"""
import os
import sys
import unittest
from unittest.mock import patch

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_fotos_gallery as galeria  # noqa: E402


class IntentoGaleria(unittest.TestCase):
    def test_menu_fotos_con_acento_y_mayusculas(self):
        self.assertTrue(galeria.es_intento_galeria("MENÚ   FOTOS"))

    def test_menu_general_no_se_delega_a_galeria(self):
        for texto in ("Menú", "menu", "1", "2", "ayuda", "opciones", "0"):
            self.assertFalse(galeria.es_intento_galeria(texto), texto)

    def test_intentos_explicitos_de_galeria(self):
        for texto in ("subir", "SUBIR FOTOS", "álbumes", "ayuda fotos",
                      "galería"):
            self.assertTrue(galeria.es_intento_galeria(texto), texto)

    def test_comando_menu_fotos_muestra_menu_sin_iniciar_subida(self):
        enviados = []
        with patch.object(galeria, "_enviar_texto",
                          side_effect=lambda tel, txt: enviados.append(txt) or True), \
             patch.object(galeria, "_crear_estado_esperando_foto") as crear:
            propio = galeria._procesar_comando_menu(
                "5218123211516", "Menú Fotos", 7)

        self.assertTrue(propio)
        crear.assert_not_called()
        self.assertEqual(len(enviados), 1)
        self.assertIn("subir", enviados[0].lower())

    def test_comando_subir_inicia_subida(self):
        enviados = []
        with patch.object(galeria, "_enviar_texto",
                          side_effect=lambda tel, txt: enviados.append(txt) or True), \
             patch.object(galeria, "_crear_estado_esperando_foto",
                          return_value=True) as crear:
            propio = galeria._procesar_comando_menu(
                "5218123211516", "subir", 7)

        self.assertTrue(propio)
        crear.assert_called_once_with(7, "5218123211516")
        self.assertTrue(enviados)


if __name__ == "__main__":
    unittest.main()
