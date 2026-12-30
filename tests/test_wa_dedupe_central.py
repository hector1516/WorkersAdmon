"""Pruebas del dedupe central de notificaciones WhatsApp (HUB_WaDedupe)."""
import unittest
from unittest import mock

import eccsa_db as db


class CursorFalso:
    def __init__(self, conexion):
        self.conexion = conexion

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=()):
        q = " ".join(str(sql).split()).upper()
        if "INSERT INTO HUB_WADEDUPE" in q:
            clave, chat, ventana = params[:3]
            marca = (clave, chat, ventana)
            if marca in self.conexion.marcas:
                self.conexion.rowcount = 0
            else:
                self.conexion.marcas.add(marca)
                self.conexion.rowcount = 1
        elif "DELETE FROM HUB_WADEDUPE" in q:
            self.conexion.rowcount = len(self.conexion.marcas)
        else:
            raise AssertionError(f"SQL inesperado: {q}")

    @property
    def rowcount(self):
        return self.conexion.rowcount

    @rowcount.setter
    def rowcount(self, valor):
        self.conexion.rowcount = valor

    def close(self):
        pass


class ConexionFalsa:
    def __init__(self):
        self.marcas = set()
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def cursor(self, *a, **k):
        return CursorFalso(self)

    def commit(self):
        pass


class DedupeCentral(unittest.TestCase):
    def test_misma_clave_chat_y_ventana_solo_pasa_una_vez(self):
        conexion = ConexionFalsa()
        with mock.patch.object(db, "get_connection", lambda: conexion):
            primero = db.reclamar_wa_dedupe("REPORTE_SERVICIO:7", "grupo@g.us",
                                             "EVENTO")
            segundo = db.reclamar_wa_dedupe("REPORTE_SERVICIO:7", "grupo@g.us",
                                             "EVENTO")
            otra_ventana = db.reclamar_wa_dedupe("RESUMEN", "grupo@g.us",
                                                  "2026-12-29")

        self.assertTrue(primero)
        self.assertFalse(segundo)
        self.assertTrue(otra_ventana)


if __name__ == "__main__":
    unittest.main()
