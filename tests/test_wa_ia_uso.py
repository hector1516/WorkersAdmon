"""
Pruebas del contador y tope diario de IA (wa_ia_uso.py).

No toca SQL Server: `_contar` y `_maximo` se sustituyen, y para registrar se
usa un cursor falso. Se vigila que:

  · el tope frene las llamadas al llegar al máximo;
  · registrar sume al contador del día;
  · sin base configurada nunca bloquee el bot.

    python -m unittest tests.test_wa_ia_uso -v
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_ia_uso  # noqa: E402


class CursorFalso:
    def __init__(self):
        self.inserts = []

    def execute(self, sql, params=None):
        if sql.strip().upper().startswith("INSERT"):
            self.inserts.append(params)

    def close(self):
        return None


class ConexionFalsa:
    def __init__(self):
        self.cur = CursorFalso()
        self.commits = 0

    def cursor(self, as_dict=False):
        return self.cur

    def commit(self):
        self.commits += 1


class UsoBase(unittest.TestCase):
    def setUp(self):
        self._contar = wa_ia_uso._contar
        self._maximo = wa_ia_uso._maximo
        self._db = wa_ia_uso._db_lista
        self._cache = dict(wa_ia_uso._cache)
        wa_ia_uso._db_lista = True
        wa_ia_uso._cache.update({"fecha": None, "usado": 0, "ts": 0.0})

    def tearDown(self):
        wa_ia_uso._contar = self._contar
        wa_ia_uso._maximo = self._maximo
        wa_ia_uso._db_lista = self._db
        wa_ia_uso._cache.update(self._cache)


class Tope(UsoBase):
    def test_permite_mientras_haya_cupo(self):
        wa_ia_uso._contar = lambda conn=None: 10
        wa_ia_uso._maximo = lambda conn=None: 250
        self.assertTrue(wa_ia_uso.puede())

    def test_frena_al_llegar_al_maximo(self):
        wa_ia_uso._contar = lambda conn=None: 250
        wa_ia_uso._maximo = lambda conn=None: 250
        self.assertFalse(wa_ia_uso.puede())
        self.assertEqual(wa_ia_uso.estado()["restante"], 0)

    def test_sin_base_no_bloquea(self):
        wa_ia_uso._db_lista = False
        self.assertTrue(wa_ia_uso.puede())


class Registro(UsoBase):
    def test_registrar_inserta_y_suma(self):
        wa_ia_uso._contar = lambda conn=None: 5
        wa_ia_uso._maximo = lambda conn=None: 250
        conn = ConexionFalsa()
        wa_ia_uso.estado(conn)          # primer conteo: 5
        self.assertTrue(wa_ia_uso.registrar("gemini", "redaccion", 7, conn=conn))
        self.assertEqual(len(conn.cur.inserts), 1)
        self.assertEqual(conn.commits, 1)
        self.assertEqual(wa_ia_uso.estado(conn)["llamadas"], 6)


if __name__ == "__main__":
    unittest.main(verbosity=2)
