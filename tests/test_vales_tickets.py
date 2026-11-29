"""
Pruebas del camino único de alta de tickets (`api/vales_tickets.py`).

Lo que se vigila:

  · que `registrar_ticket` cierre el vale con `cerrar_vale` (estatus CERRADO,
    `IdTicketCierre` y `FechaCierre`), igual que `POST /tickets` de Field, sin
    SQL paralelo en el bot;
  · que un vale ya cerrado no se vuelva a cerrar ni rompa el ticket;
  · que el folio duplicado se rechace antes de insertar.

El cursor es un doble: no se toca SQL Server ni se inserta un ticket real.

    python -m unittest tests.test_vales_tickets -v
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from api import vales_tickets  # noqa: E402


class CursorFalso:
    """Cursor que apunta lo que se ejecuta y devuelve filas en orden."""

    def __init__(self, filas=None):
        self.filas = list(filas or [])
        self.sql = []
        self.args = []
        self.rowcount = 0

    def execute(self, sql, params=()):
        self.sql.append(" ".join(str(sql).split()))
        self.args.append(tuple(params or ()))
        if "UPDATE HUB_SOLICITUDVALES" in " ".join(str(sql).split()).upper():
            self.rowcount = 1
        else:
            self.rowcount = 0

    def fetchone(self):
        return self.filas.pop(0) if self.filas else None

    def fetchall(self):
        return []

    def close(self):
        pass


class RegistroTicket(unittest.TestCase):
    def _registrar(self, filas, vale_id=12):
        cur = CursorFalso(filas)
        ok, resultado = vales_tickets.registrar_ticket(
            cur, folio="1234567890", estacion="OxxoGas Central",
            imagen=b"\xff\xd8\xff", imagen_nombre="ticket.jpg",
            id_vehiculo=9, id_usuario=7,
            id_solicitud_vale=vale_id)
        return ok, resultado, cur

    def test_inserta_y_cierra_el_vale_como_field(self):
        filas = [
            None,                                        # folio libre
            {"IdCliente": "C1", "Descripcion": "Gasolina"},  # datos del vale
            {"new_id": 55},                              # INSERT
            {"IdTicketCierre": None},                    # vale abierto
        ]
        ok, resultado, cur = self._registrar(filas)

        self.assertTrue(ok)
        self.assertEqual(resultado["id"], 55)
        self.assertIn("INSERT INTO HUB_OxxoGasTickets", cur.sql[2])
        cierre = [i for i, sql in enumerate(cur.sql)
                  if sql.upper().startswith("UPDATE HUB_SOLICITUDVALES")]
        self.assertEqual(len(cierre), 1, cur.sql)
        self.assertIn("ESTATUS = 'CERRADO'", cur.sql[cierre[0]].upper())
        self.assertEqual(cur.args[cierre[0]], (55, 12))

    def test_el_vale_cerrado_por_otro_ticket_no_se_toca(self):
        filas = [
            None,
            {"IdCliente": "C1", "Descripcion": "Gasolina"},
            {"new_id": 56},
            {"IdTicketCierre": 41},
        ]
        ok, resultado, cur = self._registrar(filas)

        self.assertTrue(ok)
        self.assertEqual(resultado["id"], 56)
        self.assertFalse(any(
            sql.upper().startswith("UPDATE HUB_SOLICITUDVALES")
            for sql in cur.sql))

    def test_folio_duplicado_no_inserta(self):
        filas = [{"Id": 41}]
        ok, motivo, cur = self._registrar(filas)

        self.assertFalse(ok)
        self.assertIn("ya está registrado", motivo)
        self.assertFalse(any("INSERT INTO HUB_OxxoGasTickets" in sql
                             for sql in cur.sql))

    def test_sin_vale_el_ticket_es_valido_y_no_cierra_nada(self):
        cur = CursorFalso([
            None,
            {"new_id": 57},
        ])
        ok, resultado = vales_tickets.registrar_ticket(
            cur, folio="1234567891", estacion="OxxoGas Norte",
            imagen=b"\xff\xd8\xff", imagen_nombre="ticket.jpg",
            id_vehiculo=9, id_usuario=7)

        self.assertTrue(ok)
        self.assertEqual(resultado["id"], 57)
        self.assertFalse(any(
            sql.upper().startswith("UPDATE HUB_SOLICITUDVALES")
            for sql in cur.sql))


if __name__ == "__main__":
    unittest.main()
