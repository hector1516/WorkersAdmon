"""
Pruebas del indice local de archivos (wa_indice_busqueda.py).

Lo que se vigila:

  · que construya el SQLite leyendo HUB_FileIndex por lotes paginados por Id;
  · que busque por nombre y por carpeta, con FTS5 o con LIKE;
  · que la fecha quede corta (YYYY-MM-DD) y el resultado tenga la forma que
    espera el bot;
  · que sin archivo devuelva lista vacia y `disponible()` sea False;
  · que un lote con error NO reemplace el indice bueno anterior;
  · que el limite se respete y el orden sea del mas reciente al mas viejo.

La conexion a SQL Server se dobla en memoria: no se toca ninguna base real.

    python -m unittest tests.test_wa_indice_busqueda -v
"""
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_indice_busqueda as indice  # noqa: E402

BASE = datetime(2026, 11, 12, 9, 0)


class BaseFalsa:
    """Tabla minima HUB_FileIndex, con paginacion por Id."""

    def __init__(self):
        self.archivos = []
        self.sqls = []
        self.error = None
        self._siguiente = 0

    def archivo(self, nombre, ruta_padre="/Aplicaciones/Siemens",
                extension=".pdf", dias=0, es_carpeta=0, tamanio=1024):
        self._siguiente += 1
        self.archivos.append({
            "Id": self._siguiente,
            "Nombre": nombre,
            "RutaPadre": ruta_padre,
            "Extension": extension,
            "FechaModificado": BASE - timedelta(days=dias),
            "EsCarpeta": es_carpeta,
            "Tamanio": tamanio,
        })
        return self._siguiente


class CursorFalso:
    def __init__(self, base):
        self.base = base
        self.todas = []

    def execute(self, sql, params=()):
        base = self.base
        q = " ".join(str(sql).split()).upper()
        base.sqls.append((q, tuple(params)))
        self.todas = []
        if base.error:
            raise base.error
        if "FROM HUB_FILEINDEX" in q:
            lote, ultimo_id = params
            filas = [a for a in base.archivos
                     if not a["EsCarpeta"] and a["Id"] > ultimo_id]
            filas.sort(key=lambda a: a["Id"])
            self.todas = [
                (a["Id"], a["Nombre"], a["RutaPadre"], a["Extension"],
                 a["FechaModificado"], a["Tamanio"])
                for a in filas[:int(lote)]
            ]

    def fetchall(self):
        return self.todas

    def close(self):
        pass


class ConexionFalsa:
    def __init__(self, base):
        self.base = base

    def cursor(self):
        return CursorFalso(self.base)


class IndiceBusquedaTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ruta = os.path.join(self.tmp.name, "busqueda_archivos.db")
        self.base = BaseFalsa()
        self.conn = ConexionFalsa(self.base)
        self._fts = indice.FTS_ACTIVO

    def tearDown(self):
        indice.FTS_ACTIVO = self._fts
        self.tmp.cleanup()

    # ── Construccion y busqueda ─────────────────────────────────────────────

    def test_01_construye_y_busca_por_nombre(self):
        self.base.archivo("Manual PLC Siemens.pdf")
        self.base.archivo("Cotizacion Fersinsa.pdf")
        total = indice.construir(conn=self.conn, ruta=self.ruta)
        self.assertEqual(total, 2)
        self.assertTrue(indice.disponible(self.ruta))

        resultados = indice.buscar("manual plc", ruta=self.ruta)
        self.assertEqual([r["nombre"] for r in resultados],
                         ["Manual PLC Siemens.pdf"])
        self.assertEqual(resultados[0]["fecha"], "2026-11-12")
        self.assertEqual(resultados[0]["tamano"], 1024)
        self.assertEqual(resultados[0]["extension"], ".pdf")

    def test_02_busca_por_carpeta(self):
        self.base.archivo("Manual.pdf", ruta_padre="/Aplicaciones/Siemens")
        self.base.archivo("Manual.pdf", ruta_padre="/Shared/Ventas")
        indice.construir(conn=self.conn, ruta=self.ruta)
        resultados = indice.buscar("siemens", ruta=self.ruta)
        self.assertEqual(len(resultados), 1)
        self.assertEqual(resultados[0]["carpeta"], "/Aplicaciones/Siemens")

    def test_03_busca_sin_fts_usa_like(self):
        indice.FTS_ACTIVO = False
        self.base.archivo("Manual PLC Siemens.pdf")
        indice.construir(conn=self.conn, ruta=self.ruta)
        con = sqlite3.connect(self.ruta)
        try:
            tabla = con.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'archivos_fts'"
            ).fetchone()
        finally:
            con.close()
        self.assertIsNone(tabla)
        self.assertEqual([r["nombre"] for r in
                          indice.buscar("siemens", ruta=self.ruta)],
                         ["Manual PLC Siemens.pdf"])

    def test_04_archivo_inexistente(self):
        self.assertFalse(indice.disponible(self.ruta))
        self.assertEqual(indice.buscar("manual", ruta=self.ruta), [])
        self.assertEqual(indice.estado(self.ruta),
                         {"disponible": False, "total": 0, "generado": None})

    def test_05_lote_con_error_conserva_el_anterior(self):
        self.base.archivo("Manual PLC Siemens.pdf")
        indice.construir(conn=self.conn, ruta=self.ruta)
        antes = indice.estado(self.ruta)

        self.base.archivo("Cotizacion Fersinsa.pdf")
        self.base.error = RuntimeError("SQL Server caido")
        with self.assertRaises(RuntimeError):
            indice.construir(conn=self.conn, ruta=self.ruta)

        self.assertEqual(indice.estado(self.ruta), antes)
        self.assertEqual([r["nombre"] for r in
                          indice.buscar("manual", ruta=self.ruta)],
                         ["Manual PLC Siemens.pdf"])
        self.assertEqual(indice.buscar("fersinsa", ruta=self.ruta), [])

    def test_06_pagina_por_id_sin_offset(self):
        for i in range(1, 6):
            self.base.archivo(f"Archivo {i}.pdf", dias=i)
        total = indice.construir(conn=self.conn, ruta=self.ruta, lote=2)
        self.assertEqual(total, 5)
        consultas = [sql for sql, _ in self.base.sqls]
        self.assertTrue(consultas)
        for sql in consultas:
            self.assertNotIn("OFFSET", sql)
            self.assertNotIn("FECHAMODIFICADO DESC", sql)
        ultimos = [params[1] for sql, params in self.base.sqls]
        self.assertEqual(ultimos, [0, 2, 4])

    def test_07_orden_y_limite(self):
        for i in range(1, 6):
            self.base.archivo(f"Manual {i}.pdf", dias=i)
        indice.construir(conn=self.conn, ruta=self.ruta)
        resultados = indice.buscar("manual", limite=3, ruta=self.ruta)
        self.assertEqual([r["nombre"] for r in resultados],
                         ["Manual 1.pdf", "Manual 2.pdf", "Manual 3.pdf"])

    def test_08_solo_archivos_nunca_carpetas(self):
        self.base.archivo("Siemens", es_carpeta=1, extension="")
        self.base.archivo("Manual Siemens.pdf")
        indice.construir(conn=self.conn, ruta=self.ruta)
        self.assertEqual([r["nombre"] for r in
                          indice.buscar("siemens", ruta=self.ruta)],
                         ["Manual Siemens.pdf"])

    def test_09_consulta_sin_palabras(self):
        self.base.archivo("Manual PLC Siemens.pdf")
        indice.construir(conn=self.conn, ruta=self.ruta)
        self.assertEqual(indice.buscar("%%%", ruta=self.ruta), [])
        self.assertEqual(indice.buscar("   ", ruta=self.ruta), [])

    def test_10_indice_corrupto_no_rompe(self):
        with open(self.ruta, "w", encoding="utf-8") as fh:
            fh.write("esto no es sqlite")
        self.assertTrue(indice.disponible(self.ruta))
        self.assertEqual(indice.buscar("manual", ruta=self.ruta), [])
        self.assertEqual(indice.estado(self.ruta)["total"], 0)


if __name__ == "__main__":
    unittest.main()
