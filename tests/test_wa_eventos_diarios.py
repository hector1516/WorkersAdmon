"""
Pruebas de los avisos diarios de cumpleaños, aniversarios y cotizaciones.

    python -m unittest tests.test_wa_eventos_diarios -v
"""
import os
import sys
import unittest
from datetime import date

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_eventos_diarios as ev  # noqa: E402


class EventosBase(unittest.TestCase):
    def setUp(self):
        self._filas = ev._filas
        self._enviar = ev._enviar
        self._config = ev._config
        self._ya = ev._ya_enviado
        self._registrar = ev._registrar
        self.enviados = []
        self.usuarios = [
            {"Id": 2, "Nombre": "Hector Pena", "FechaNacimiento": date(1990, 11, 30),
             "FechaIngreso": date(2011, 11, 30), "Telefono": "521111111111"},
            {"Id": 3, "Nombre": "Alejandro Mata", "FechaNacimiento": None,
             "FechaIngreso": None, "Telefono": "522222222222"},
        ]
        self.cotizaciones = [
            {"Folio": 1321, "IdCliente": "HUSA", "Cliente": "Hussmann",
             "Contacto": "Americo", "Descripcion": "Sensor", "Fecha": date(2026, 11, 10),
             "Autor": "Hector Pena", "Nota": ""},
        ]
        ev._enviar = lambda telefono, texto: (
            self.enviados.append((telefono, texto)) or (True, "ok"))
        ev._config = lambda conn: (True, [3])
        ev._ya_enviado = lambda *a, **k: False
        ev._registrar = lambda *a, **k: None

        def filas(conn, sql, params=()):
            if "IndiceMateriales" in sql:
                return list(self.cotizaciones)
            return list(self.usuarios)

        ev._filas = filas

    def tearDown(self):
        ev._filas = self._filas
        ev._enviar = self._enviar
        ev._config = self._config
        ev._ya_enviado = self._ya
        ev._registrar = self._registrar


class Felicitaciones(EventosBase):
    def test_festejado_y_aviso_grupal(self):
        total = ev.felicitaciones(None, date(2026, 11, 30))
        self.assertEqual(total, 2)
        personal = self.enviados[0]
        self.assertIn("Feliz cumpleaños", personal[1])
        self.assertIn("años en ECCSA", personal[1])
        grupal = self.enviados[1]
        self.assertIn("Hector Pena", grupal[1])
        self.assertNotIn("Alejandro Mata", grupal[1])

    def test_cumple_desde_curp_si_falta_fecha(self):
        self.usuarios[0]["FechaNacimiento"] = None
        self.usuarios[0]["CurpRfc"] = "PEGH901130HNLXXX01"
        self.assertEqual(ev.felicitaciones(None, date(2026, 11, 30)), 2)
        self.assertIn("Feliz cumpleaños", self.enviados[0][1])

    def test_sin_eventos_no_manda(self):
        self.usuarios[0]["FechaNacimiento"] = date(1990, 1, 1)
        self.usuarios[0]["FechaIngreso"] = date(2011, 1, 1)
        self.assertEqual(ev.felicitaciones(None, date(2026, 11, 30)), 0)
        self.assertEqual(self.enviados, [])


class Cotizaciones(EventosBase):
    def test_ciclo_no_manda_cotizaciones_sueltas(self):
        from datetime import datetime
        from unittest import mock

        class ConexionFalsa:
            def close(self):
                pass

        class DbFalsa:
            def get_connection(self):
                return ConexionFalsa()

        with mock.patch.object(ev, "now_mx", return_value=datetime(2026, 11, 30, 9, 5)), \
                mock.patch.object(ev, "db", DbFalsa()), \
                mock.patch.object(ev, "felicitaciones", return_value=0):
            total = ev.ciclo()[1]

        self.assertEqual(total, 0)
        self.assertEqual(self.enviados, [])

    def test_anios(self):
        self.assertEqual(ev._anios(date(2011, 11, 30), date(2026, 11, 30)), 15)
        self.assertEqual(ev._anios(date(2011, 12, 1), date(2026, 11, 30)), 14)


if __name__ == "__main__":
    unittest.main(verbosity=2)
