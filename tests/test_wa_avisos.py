"""
Pruebas de la capa de datos de avisos proactivos (wa_avisos.py).

Lo que se vigila:

  · que cada aviso traiga exactamente las cinco llaves del contrato;
  · que un saldo sano no genere aviso y uno bajo sí;
  · que estén los seis tipos cuando hay datos de los seis;
  · que un tipo con la consulta rota no tumbe a los demás;
  · que las claves sean únicas (sirven para dedupe);
  · que no se mande nada: es solo lectura.

La conexión se dobla en memoria; no se toca SQL Server.

    python -m unittest tests.test_wa_avisos -v
"""
import os
import sys
import unittest
from datetime import datetime, timedelta
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_avisos as wa  # noqa: E402

AHORA = datetime(2026, 11, 28, 18, 35)
HOY = datetime(2026, 11, 28, 9, 0)
VIEJO = AHORA - timedelta(days=3)

LLAVES = {"tipo", "titulo", "detalle", "link", "clave"}


class BaseFalsa:
    def __init__(self):
        self.config = {
            "govale_saldo": "500.00",
            "govale_umbral": "2000",
            "wa_avisos_firma_horas": "24",
            "wa_avisos_ticket_horas": "24",
            "wa_avisos_vale_horas": "48",
            "wa_avisos_cotizacion_dias": "7",
        }
        self.vales_generados = []     # (Id, MontoUnit, FechaSolicitud)
        self.vales_sin_comprobar = []  # (Id, MontoUnit, FechaSolicitud)
        self.reportes = []            # (IdReporte, Folio, Cliente, Fecha)
        self.tickets = []             # (Id, FolioTicket, FechaRegistro)
        self.cotizaciones = []        # (Folio, Cliente, Fecha)
        self.errores = []             # fragmentos de SQL que fallan
        self.sqls = []

    def cursor(self, *a, **k):
        return CursorFalso(self)


class CursorFalso:
    def __init__(self, base):
        self.base = base
        self.una = None
        self.todas = []

    def execute(self, sql, params=()):
        q = " ".join(str(sql).split()).upper()
        b = self.base
        b.sqls.append((q, tuple(params or ())))
        self.una = None
        self.todas = []

        for fragmento in b.errores:
            if fragmento.upper() in q:
                raise RuntimeError(f"fallo simulado en {fragmento}")

        if "FROM HUB_CONFIG" in q:
            self.todas = [(clave, b.config[clave]) for clave in params
                          if clave in b.config]

        elif "FROM HUB_SOLICITUDVALES" in q and "NOT EXISTS" in q:
            self.todas = list(b.vales_sin_comprobar)

        elif "FROM HUB_SOLICITUDVALES" in q:
            self.todas = list(b.vales_generados)

        elif "FROM REPORTESSERVICIO" in q:
            self.todas = list(b.reportes)

        elif "FROM HUB_OXXOGASTICKETS" in q:
            self.todas = list(b.tickets)

        elif "FROM INDICEMATERIALES" in q:
            self.todas = list(b.cotizaciones)

        else:
            raise AssertionError(f"SQL inesperado: {q}")

    def fetchone(self):
        return self.una

    def fetchall(self):
        return self.todas

    def close(self):
        pass


def con_datos():
    base = BaseFalsa()
    base.vales_generados = [(11, 300.0, HOY)]
    base.vales_sin_comprobar = [(9, 250.0, VIEJO)]
    base.reportes = [(5, "RS-00005", "ACME", VIEJO)]
    base.tickets = [(3, "T-900", VIEJO)]
    base.cotizaciones = [(88, "Cliente X", VIEJO)]
    return base


class TestContrato(unittest.TestCase):
    def test_llaves_uniformes(self):
        avisos = wa.pendientes(conn=con_datos(), ahora=AHORA)
        self.assertTrue(avisos)
        for aviso in avisos:
            self.assertEqual(set(aviso), LLAVES)
            for valor in aviso.values():
                self.assertIsInstance(valor, str)

    def test_claves_unicas(self):
        avisos = wa.pendientes(conn=con_datos(), ahora=AHORA)
        claves = [a["clave"] for a in avisos]
        self.assertEqual(len(claves), len(set(claves)))

    def test_los_seis_tipos_cuando_hay_datos(self):
        avisos = wa.pendientes(conn=con_datos(), ahora=AHORA)
        tipos = {a["tipo"] for a in avisos}
        self.assertEqual(tipos, {
            "vale_generado", "saldo_bajo", "reporte_sin_firma",
            "ticket_sin_vale", "cotizacion_sin_seguimiento",
            "vale_sin_comprobar",
        })

    def test_ordenado_por_tipo_y_clave(self):
        avisos = wa.pendientes(conn=con_datos(), ahora=AHORA)
        orden = [(a["tipo"], a["clave"]) for a in avisos]
        self.assertEqual(orden, sorted(orden))


class TestSaldo(unittest.TestCase):
    def test_saldo_bajo_genera_aviso(self):
        avisos = wa.pendientes(conn=con_datos(), ahora=AHORA)
        saldo = [a for a in avisos if a["tipo"] == "saldo_bajo"]
        self.assertEqual(len(saldo), 1)
        self.assertIn("$500.00", saldo[0]["detalle"])
        self.assertEqual(saldo[0]["clave"], "saldo:govale")

    def test_saldo_sano_no_genera_aviso(self):
        base = con_datos()
        base.config["govale_saldo"] = "2500"
        avisos = wa.pendientes(conn=base, ahora=AHORA)
        self.assertFalse([a for a in avisos if a["tipo"] == "saldo_bajo"])

    def test_saldo_cero_no_avisa(self):
        base = con_datos()
        base.config["govale_saldo"] = "0"
        avisos = wa.pendientes(conn=base, ahora=AHORA)
        self.assertFalse([a for a in avisos if a["tipo"] == "saldo_bajo"])


class TestEnlaces(unittest.TestCase):
    def test_enlaces_apuntan_a_las_rutas_reales(self):
        avisos = {a["tipo"]: a for a in wa.pendientes(
            conn=con_datos(), ahora=AHORA)}
        self.assertEqual(avisos["vale_generado"]["link"],
                         "https://field.ecc-sa.com.mx/vales")
        self.assertTrue(avisos["reporte_sin_firma"]["link"].endswith(
            "/reportes/5/firma"))
        self.assertEqual(avisos["ticket_sin_vale"]["link"],
                         "https://field.ecc-sa.com.mx/tickets")
        self.assertTrue(avisos["cotizacion_sin_seguimiento"]["link"].endswith(
            "/cotizaciones/88"))


class TestAislamiento(unittest.TestCase):
    def test_un_detector_roto_no_tumba_a_los_demas(self):
        base = con_datos()
        base.errores = ["FROM REPORTESSERVICIO"]
        avisos = wa.pendientes(conn=base, ahora=AHORA)
        tipos = {a["tipo"] for a in avisos}
        self.assertNotIn("reporte_sin_firma", tipos)
        self.assertIn("vale_generado", tipos)
        self.assertIn("saldo_bajo", tipos)

    def test_sin_conexion_devuelve_lista_vacia(self):
        with mock.patch("eccsa_db.get_connection",
                        side_effect=RuntimeError("sin BD")):
            avisos = wa.pendientes(conn=None, ahora=AHORA)
        self.assertEqual(avisos, [])

    def test_no_escribe_nada(self):
        base = con_datos()
        wa.pendientes(conn=base, ahora=AHORA)
        escrituras = [q for q, _ in base.sqls
                      if q.startswith(("INSERT", "UPDATE", "DELETE", "MERGE"))]
        self.assertEqual(escrituras, [])


if __name__ == "__main__":
    unittest.main()
