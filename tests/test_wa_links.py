"""
Pruebas de los enlaces profundos (wa_links.py).

Lo que se vigila:

  · la URL exacta de cada ruta que existe hoy en Field y en Admon;
  · que un id vacío caiga a la lista y no deje `//` ni una ruta rota;
  · que la firma remota use `/firma-remota` y la normal `/firma`;
  · que los ids se escapen (no se cuele una barra en la URL).

Son funciones puras: no se toca la red ni la base.

    python -m unittest tests.test_wa_links -v
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_links  # noqa: E402


class TestField(unittest.TestCase):
    def test_vales_es_la_lista_y_no_depende_del_id(self):
        self.assertEqual(wa_links.vale(12), "https://field.ecc-sa.com.mx/vales")
        self.assertEqual(wa_links.vale(), "https://field.ecc-sa.com.mx/vales")

    def test_reporte(self):
        self.assertEqual(wa_links.reporte(42),
                         "https://field.ecc-sa.com.mx/reportes/42")

    def test_reporte_sin_id_cae_a_la_lista(self):
        self.assertEqual(wa_links.reporte(""),
                         "https://field.ecc-sa.com.mx/reportes")

    def test_pdf(self):
        self.assertEqual(wa_links.reporte_pdf(42),
                         "https://field.ecc-sa.com.mx/reportes/42/pdf")

    def test_firma_en_sitio_y_remota(self):
        self.assertEqual(wa_links.firma(42),
                         "https://field.ecc-sa.com.mx/reportes/42/firma")
        self.assertEqual(wa_links.firma(42, remota=True),
                         "https://field.ecc-sa.com.mx/reportes/42/firma-remota")

    def test_tickets(self):
        self.assertEqual(wa_links.ticket(9),
                         "https://field.ecc-sa.com.mx/tickets")

    def test_kilometros(self):
        self.assertEqual(wa_links.kilometros(),
                         "https://field.ecc-sa.com.mx/kilometros")

    def test_remision_vive_en_field(self):
        self.assertEqual(wa_links.remision(7),
                         "https://field.ecc-sa.com.mx/remisiones/7")


class TestAdmon(unittest.TestCase):
    def test_cotizacion(self):
        self.assertEqual(wa_links.cotizacion(1234),
                         "https://admon.ecc-sa.com.mx/cotizaciones/1234")

    def test_cotizacion_sin_folio_cae_a_la_lista(self):
        self.assertEqual(wa_links.cotizacion(None),
                         "https://admon.ecc-sa.com.mx/cotizaciones")

    def test_cliente(self):
        self.assertEqual(wa_links.cliente(77),
                         "https://admon.ecc-sa.com.mx/clientes/77")


class TestEscapado(unittest.TestCase):
    def test_no_se_cuela_una_barra_en_el_id(self):
        self.assertEqual(wa_links.reporte("1/../../admin"),
                         "https://field.ecc-sa.com.mx/reportes/1%2F..%2F..%2Fadmin")

    def test_espacios_se_recortan(self):
        self.assertEqual(wa_links.cotizacion(" 55 "),
                         "https://admon.ecc-sa.com.mx/cotizaciones/55")


if __name__ == "__main__":
    unittest.main()
