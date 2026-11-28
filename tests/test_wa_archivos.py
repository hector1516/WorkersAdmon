"""
Pruebas de la busqueda de archivos del repositorio (wa_archivos.py).

Lo que se vigila:

  · que encuentre por nombre y por carpeta, con el indice SQLite local;
  · que ordene del mas reciente al mas viejo y respete el limite;
  · que una consulta de menos de 3 caracteres no toque el indice;
  · que solo salgan archivos (nunca carpetas) y del mas reciente al mas viejo;
  · que el resultado traiga nombre, carpeta, fecha, extension y tamano, y
    NUNCA la ruta completa del servidor;
  · que la busqueda NO abra SQL Server: `conn` se ignora;
  · que un indice ausente o roto devuelva lista vacia, no una excepcion.

El indice se construye en un SQLite temporal con un doble de HUB_FileIndex.

    python -m unittest tests.test_wa_archivos -v
"""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_archivos  # noqa: E402
import wa_indice_busqueda as indice  # noqa: E402

YO = 7
BASE = datetime(2026, 11, 12, 9, 0)


class BaseFalsa:
    """Tabla minima HUB_FileIndex para construir el indice."""

    def __init__(self):
        self.archivos = []
        self.sqls = []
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
        base.sqls.append((" ".join(str(sql).split()), tuple(params)))
        self.todas = []
        if "FROM HUB_FILEINDEX" in " ".join(str(sql).split()).upper():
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


class ConexionProhibida:
    """Si la busqueda la usa, la prueba falla: no debe tocar SQL Server."""

    def cursor(self):
        raise AssertionError("wa_archivos no debe consultar SQL Server")


class WaArchivosTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ruta = os.path.join(self.tmp.name, "busqueda_archivos.db")
        self._env = os.environ.get("WA_BUSQUEDA_DB")
        os.environ["WA_BUSQUEDA_DB"] = self.ruta
        self.base = BaseFalsa()
        self.conn = ConexionFalsa(self.base)

    def tearDown(self):
        if self._env is None:
            os.environ.pop("WA_BUSQUEDA_DB", None)
        else:
            os.environ["WA_BUSQUEDA_DB"] = self._env
        self.tmp.cleanup()

    def construir(self):
        indice.construir(conn=self.conn, ruta=self.ruta)

    # ── Busqueda ────────────────────────────────────────────────────────────

    def test_01_encuentra_por_nombre(self):
        self.base.archivo("Manual PLC Siemens.pdf")
        self.base.archivo("Cotizacion Fersinsa.pdf")
        self.construir()
        resultados = wa_archivos.buscar(YO, "manual plc")
        self.assertEqual([r["nombre"] for r in resultados],
                         ["Manual PLC Siemens.pdf"])

    def test_02_encuentra_por_carpeta(self):
        self.base.archivo("Manual.pdf", ruta_padre="/Aplicaciones/Siemens")
        self.base.archivo("Manual.pdf", ruta_padre="/Shared/Ventas")
        self.construir()
        resultados = wa_archivos.buscar(YO, "siemens")
        self.assertEqual(len(resultados), 1)
        self.assertEqual(resultados[0]["carpeta"], "/Aplicaciones/Siemens")

    def test_03_orden_y_limite(self):
        self.base.archivo("Viejo.pdf", dias=9)
        self.base.archivo("Nuevo.pdf", dias=1)
        self.base.archivo("Medio.pdf", dias=5)
        self.construir()
        resultados = wa_archivos.buscar(YO, "pdf", limite=3)
        self.assertEqual([r["nombre"] for r in resultados],
                         ["Nuevo.pdf", "Medio.pdf", "Viejo.pdf"])
        self.assertEqual(len(wa_archivos.buscar(YO, "pdf", limite=0)), 1)
        for dias in range(1, 16):
            self.base.archivo(f"Manual {dias}.pdf", dias=dias)
        self.construir()
        self.assertEqual(len(wa_archivos.buscar(YO, "manual", limite=99)),
                         wa_archivos.LIMITE_MAX)

    def test_04_consulta_corta_no_toca_el_indice(self):
        self.base.archivo("Manual PLC Siemens.pdf")
        self.construir()
        self.base.sqls.clear()
        self.assertEqual(wa_archivos.buscar(YO, ""), [])
        self.assertEqual(wa_archivos.buscar(YO, "ab"), [])
        self.assertEqual(wa_archivos.buscar(YO, "   "), [])
        self.assertEqual(self.base.sqls, [])

    def test_05_solo_archivos_nunca_carpetas(self):
        self.base.archivo("Siemens", es_carpeta=1, extension="")
        self.base.archivo("Manual Siemens.pdf")
        self.construir()
        resultados = wa_archivos.buscar(YO, "siemens")
        self.assertEqual([r["nombre"] for r in resultados],
                         ["Manual Siemens.pdf"])

    def test_06_forma_del_resultado_sin_ruta_completa(self):
        self.base.archivo("Manual PLC Siemens.pdf",
                          ruta_padre="/Aplicaciones/Siemens",
                          tamanio=2048)
        self.construir()
        resultado = wa_archivos.buscar(YO, "manual")[0]
        self.assertEqual(set(resultado),
                         {"nombre", "carpeta", "fecha", "extension", "tamano"})
        self.assertEqual(resultado["carpeta"], "/Aplicaciones/Siemens")
        self.assertEqual(resultado["extension"], ".pdf")
        self.assertEqual(resultado["tamano"], 2048)
        self.assertNotIn("RutaCompleta", resultado)
        self.assertEqual(resultado["fecha"], "12 nov")

    def test_07_usuario_invalido_no_toca_el_indice(self):
        self.base.archivo("Manual PLC Siemens.pdf")
        self.construir()
        self.base.sqls.clear()
        self.assertEqual(wa_archivos.buscar(None, "manual"), [])
        self.assertEqual(wa_archivos.buscar(0, "manual"), [])
        self.assertEqual(wa_archivos.buscar("telefono", "manual"), [])
        self.assertEqual(self.base.sqls, [])

    # ── Indice local, nunca SQL Server ──────────────────────────────────────

    def test_08_buscar_usa_el_indice_local_y_no_sql_server(self):
        self.base.archivo("Manual PLC Siemens.pdf")
        self.construir()
        resultados = wa_archivos.buscar(YO, "manual",
                                        conn=ConexionProhibida())
        self.assertEqual([r["nombre"] for r in resultados],
                         ["Manual PLC Siemens.pdf"])

    def test_09_sin_indice_no_rompe(self):
        self.base.archivo("Manual PLC Siemens.pdf")
        self.assertEqual(wa_archivos.buscar(YO, "manual",
                                            conn=ConexionProhibida()), [])

    def test_10_indice_roto_no_rompe(self):
        with open(self.ruta, "w", encoding="utf-8") as fh:
            fh.write("esto no es sqlite")
        self.assertEqual(wa_archivos.buscar(YO, "manual"), [])


if __name__ == "__main__":
    unittest.main()
