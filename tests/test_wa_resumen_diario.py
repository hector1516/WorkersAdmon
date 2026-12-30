"""Pruebas del resumen diario por WhatsApp: worker retirado (2026-12-29)."""
import os
import sys
import unittest
from datetime import datetime

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_resumen_diario as rd  # noqa: E402


class BaseFalsa:
    def __init__(self):
        self.config = {}
        self.commits = 0
        self.cerrada = False

    def cursor(self, *a, **k):
        raise AssertionError("el worker retirado no debe consultar la BD")

    def commit(self):
        self.commits += 1

    def close(self):
        self.cerrada = True


class ResumenRetirado(unittest.TestCase):
    def test_ninguna_hora_manda_ni_marca(self):
        base = BaseFalsa()
        llamadas = []
        for ahora in (datetime(2026, 11, 28, 10, 0),
                      datetime(2026, 11, 28, 18, 35)):
            detalle, enviados = rd.ciclo(
                ahora=ahora, conn=base,
                enviar=lambda chat, texto: llamadas.append((chat, texto)) or (True, "ok"))
            self.assertEqual((detalle, enviados),
                             ("resumen deshabilitado", 0))
        self.assertEqual(llamadas, [])
        self.assertEqual(base.commits, 0)

    def test_hora_invalida_cae_a_1830(self):
        self.assertEqual(rd._hora("no es hora"), (18, 30))
        self.assertEqual(rd._hora("18"), (18, 0))
        self.assertEqual(rd._hora(" 8:05 "), (8, 5))

    def test_telefonos_invalidos_se_rechazan(self):
        cfg = {"telefonos": "5218123211516, 123, 12345"}
        destinos = rd.telefonos(cfg)
        self.assertEqual(destinos, ["5218123211516@c.us"])


if __name__ == "__main__":
    unittest.main()
