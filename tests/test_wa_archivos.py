"""
Pruebas de la busqueda de archivos del repositorio (wa_archivos.py).

Lo que se vigila:

  · que encuentre por nombre y por ruta;
  · que ordene del mas reciente al mas viejo y respete el limite;
  · que una consulta de menos de 3 caracteres no toque la base;
  · que `%`, `_` y `[` escritos por el usuario no abran el repositorio entero;
  · que solo salgan archivos (nunca carpetas);
  · que el resultado traiga nombre, carpeta, fecha, extension y tamano, y
    NUNCA la ruta completa del servidor;
  · que un error de base devuelva lista vacia y no una excepcion.

La conexion se dobla en memoria: no se toca SQL Server.

    python -m unittest tests.test_wa_archivos -v
"""
import os
import sys
import unittest
from datetime import timedelta

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_archivos  # noqa: E402
from tz_mx import now_mx  # noqa: E402

YO = 7


class BaseFalsa:
    """Tabla minima: HUB_FileIndex."""

    def __init__(self):
        self.archivos = []          # dicts con Id, Nombre, Ruta...
        self.error = None
        self.sqls = []
        self._siguiente = 100

    def archivo(self, nombre, ruta_padre="/Aplicaciones/Siemens",
                extension=".pdf", dias=1, es_carpeta=0, tamanio=1024):
        self._siguiente += 1
        self.archivos.append({
            "Id": self._siguiente,
            "Nombre": nombre,
            "RutaCompleta": f"{ruta_padre}/{nombre}".replace("//", "/"),
            "RutaPadre": ruta_padre,
            "Extension": extension,
            "FechaModificado": now_mx() - timedelta(days=dias),
            "EsCarpeta": es_carpeta,
            "Tamanio": tamanio,
        })
        return self._siguiente


def _coincide(texto, patron):
    """LIKE simple: el patron ya viene con comodines escapados entre corchetes."""
    limpio = (patron[1:-1].replace("[[]", "[").replace("[%]", "%")
              .replace("[_]", "_"))
    return limpio.casefold() in str(texto or "").casefold()


class CursorFalso:
    def __init__(self, base):
        self.base = base
        self.todas = []

    def execute(self, sql, params=()):
        base = self.base
        q = " ".join(str(sql).split()).upper()
        base.sqls.append((q, tuple(params)))
        if base.error:
            raise base.error

        if "FROM HUB_FILEINDEX" in q:
            limite, patron_nombre, patron_ruta = params
            filas = [
                a for a in base.archivos
                if not a["EsCarpeta"]
                and (_coincide(a["Nombre"], patron_nombre)
                     or _coincide(a["RutaCompleta"], patron_ruta))
            ]
            filas.sort(key=lambda a: (a["FechaModificado"], a["Id"]),
                       reverse=True)
            self.todas = [
                (a["Nombre"], a["RutaPadre"], a["FechaModificado"],
                 a["Extension"], a["Tamanio"])
                for a in filas[:int(limite)]
            ]
        else:
            self.todas = []

    def fetchall(self):
        return self.todas

    def close(self):
        pass


class ConexionFalsa:
    def __init__(self, base):
        self.base = base

    def cursor(self):
        return CursorFalso(self.base)


class WaArchivosTest(unittest.TestCase):
    def setUp(self):
        self.base = BaseFalsa()
        self.conn = ConexionFalsa(self.base)

    # ── Busqueda ────────────────────────────────────────────────────────────

    def test_01_encuentra_por_nombre(self):
        self.base.archivo("Manual PLC Siemens.pdf")
        self.base.archivo("Cotizacion Fersinsa.pdf")
        resultados = wa_archivos.buscar(YO, "manual plc", conn=self.conn)
        self.assertEqual([r["nombre"] for r in resultados],
                         ["Manual PLC Siemens.pdf"])

    def test_02_encuentra_por_ruta(self):
        self.base.archivo("Manual.pdf", ruta_padre="/Aplicaciones/Siemens")
        self.base.archivo("Manual.pdf", ruta_padre="/Shared/Ventas")
        resultados = wa_archivos.buscar(YO, "siemens", conn=self.conn)
        self.assertEqual(len(resultados), 1)
        self.assertEqual(resultados[0]["carpeta"], "/Aplicaciones/Siemens")

    def test_03_orden_por_fecha_mas_reciente(self):
        self.base.archivo("Viejo.pdf", dias=20)
        self.base.archivo("Nuevo.pdf", dias=2)
        self.base.archivo("Medio.pdf", dias=9)
        resultados = wa_archivos.buscar(YO, "pdf", limite=3, conn=self.conn)
        self.assertEqual([r["nombre"] for r in resultados],
                         ["Nuevo.pdf", "Medio.pdf", "Viejo.pdf"])

    def test_04_limite_respetado_y_acotado(self):
        for dias in range(1, 16):
            self.base.archivo(f"Manual {dias}.pdf", dias=dias)
        self.assertEqual(len(wa_archivos.buscar(YO, "manual", limite=3,
                                                conn=self.conn)), 3)
        self.assertEqual(len(wa_archivos.buscar(YO, "manual", limite=0,
                                                conn=self.conn)), 1)
        self.assertEqual(len(wa_archivos.buscar(YO, "manual", limite=99,
                                                conn=self.conn)),
                         wa_archivos.LIMITE_MAX)

    def test_05_consulta_corta_no_toca_la_base(self):
        self.base.archivo("Manual PLC Siemens.pdf")
        self.assertEqual(wa_archivos.buscar(YO, "", conn=self.conn), [])
        self.assertEqual(wa_archivos.buscar(YO, "ab", conn=self.conn), [])
        self.assertEqual(wa_archivos.buscar(YO, "   ", conn=self.conn), [])
        self.assertEqual(self.base.sqls, [])

    def test_06_comodines_escapados(self):
        self.base.archivo("Manual de % pruebas.pdf")
        self.base.archivo("Manual PLC Siemens.pdf")
        # `%` y `_` no son comodines: solo coinciden literalmente.
        self.assertEqual([r["nombre"] for r in
                          wa_archivos.buscar(YO, "100%", conn=self.conn)], [])
        self.assertEqual([r["nombre"] for r in
                          wa_archivos.buscar(YO, "a_b", conn=self.conn)], [])
        self.assertEqual([r["nombre"] for r in
                          wa_archivos.buscar(YO, "[pdf]", conn=self.conn)], [])
        self.assertEqual([r["nombre"] for r in
                          wa_archivos.buscar(YO, "% pruebas", conn=self.conn)],
                         ["Manual de % pruebas.pdf"])

    def test_07_solo_archivos_nunca_carpetas(self):
        self.base.archivo("Siemens", es_carpeta=1, extension="")
        self.base.archivo("Manual Siemens.pdf")
        resultados = wa_archivos.buscar(YO, "siemens", conn=self.conn)
        self.assertEqual([r["nombre"] for r in resultados],
                         ["Manual Siemens.pdf"])

    def test_08_forma_del_resultado_sin_ruta_completa(self):
        self.base.archivo("Manual PLC Siemens.pdf",
                          ruta_padre="/Aplicaciones/Siemens",
                          tamanio=2048)
        resultado = wa_archivos.buscar(YO, "manual", conn=self.conn)[0]
        self.assertEqual(set(resultado),
                         {"nombre", "carpeta", "fecha", "extension", "tamano"})
        self.assertEqual(resultado["carpeta"], "/Aplicaciones/Siemens")
        self.assertEqual(resultado["extension"], ".pdf")
        self.assertEqual(resultado["tamano"], 2048)
        self.assertNotIn("RutaCompleta", resultado)
        # Fecha corta, la que entiende WhatsApp: dia y mes.
        hoy = now_mx() - timedelta(days=1)
        self.assertEqual(resultado["fecha"],
                         f"{hoy.day} {wa_archivos.MESES[hoy.month - 1]}")

    def test_09_usuario_invalido_no_toca_la_base(self):
        self.base.archivo("Manual PLC Siemens.pdf")
        self.assertEqual(wa_archivos.buscar(None, "manual", conn=self.conn), [])
        self.assertEqual(wa_archivos.buscar(0, "manual", conn=self.conn), [])
        self.assertEqual(wa_archivos.buscar("telefono", "manual",
                                            conn=self.conn), [])
        self.assertEqual(self.base.sqls, [])

    # ── Errores ─────────────────────────────────────────────────────────────

    def test_10_error_de_base_no_rompe(self):
        self.base.error = RuntimeError("SQL Server caido")
        self.assertEqual(wa_archivos.buscar(YO, "manual", conn=self.conn), [])


if __name__ == "__main__":
    unittest.main()
