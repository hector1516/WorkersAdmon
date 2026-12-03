import unittest

from govale_detalle import parsear_detalle


TEXTO = """
Saldo actual:$0.00
Importe original:
$ 500.00
Fecha de creación:
03/12/2026
Código:
850117549
Movimientos:
Creación
03/12/2026 - 11:12
MX$500.00
Envío
03/12/2026 - 11:12
MX$500.00
Redención desde Estación
03/12/2026 - 11:20
-MX$500.00
MX$0.00
"""


class DetalleGoVale(unittest.TestCase):
    def test_extrae_creacion_envio_y_uso(self):
        d = parsear_detalle(TEXTO)
        self.assertEqual(str(d["fecha_creacion"]), "2026-12-03 11:12:00")
        self.assertEqual(str(d["fecha_envio"]), "2026-12-03 11:12:00")
        self.assertEqual(str(d["fecha_uso"]), "2026-12-03 11:20:00")

    def test_sin_redencion_no_inventa_uso(self):
        d = parsear_detalle(TEXTO.replace("Redención desde Estación", "Otro movimiento"))
        self.assertIsNone(d["fecha_uso"])


if __name__ == "__main__":
    unittest.main()
