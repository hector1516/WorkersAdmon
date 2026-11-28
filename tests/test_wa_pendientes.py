"""
Pruebas del resumen de pendientes del bot de WhatsApp (wa_pendientes.py).

Lo que se vigila:

  · que un usuario con vales + kilometros + reporte reciba los tres bloques;
  · que un usuario con solo vales reciba solo ese bloque;
  · que sin nada se diga «No tienes pendientes»;
  · que las cotizaciones solo salgan para quien esta autorizado;
  · que un error en una consulta no tumbe las demas;
  · que el mensaje nunca pase de 800 caracteres (recorta con «y N mas»).

La conexion se dobla en memoria: no se toca SQL Server.

    python -m unittest tests.test_wa_pendientes -v
"""
import json
import os
import sys
import unittest
from datetime import datetime, timedelta

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from tz_mx import now_mx  # noqa: E402
import wa_pendientes  # noqa: E402
import wa_recordatorios  # noqa: E402

YO = 7
AUTORIZADO = 11
LUNES = wa_recordatorios.desde_lunes(now_mx())
SEMANA_PASADA = LUNES - timedelta(days=10)


class BaseFalsa:
    def __init__(self):
        self.vales = []          # (Id, IdSolicitante, Estatus, FechaSolicitud)
        self.comprobantes = set()
        self.autos = []          # (Id, MarcaModelo, Placas, IdUsuarioAsignado)
        self.km = []             # (Kilometros, FechaHora, IdUsuario, IdAutomovil)
        self.reportes = []       # (Folio, Cliente, Fecha, Estatus, IdUsuario,
                                 #  Eliminado, IdReporte)
        self.tickets = []        # (Id, IdUsuario, IdSolicitudVale)
        self.materiales = []     # (Folio, Color, Fecha)
        self.nombre = "Hector"
        self.config = None
        self.errores = []        # fragmentos de SQL que deben fallar
        self.sqls = []


class CursorFalso:
    def __init__(self, base):
        self.base = base
        self.una = None

    def execute(self, sql, params=()):
        base = self.base
        q = " ".join(str(sql).split()).upper()
        base.sqls.append((q, tuple(params)))
        for fragmento in base.errores:
            if fragmento.upper() in q:
                raise RuntimeError(f"fallo simulado en {fragmento}")
        self.una = None

        if "FROM HUB_CONFIG" in q:
            self.una = (base.config,) if base.config is not None else None

        elif "FROM HUB_SOLICITUDVALES" in q:
            yo = params[0]
            filas = [v for v in base.vales
                     if v[1] == yo and v[2] == "GENERADO"
                     and v[0] not in base.comprobantes]
            if filas:
                self.una = (len(filas), min(v[3] for v in filas))

        elif "FROM HUB_AUTOMOVILES" in q:
            yo = params[0]
            filas = sorted((a for a in base.autos if a[3] == yo),
                           key=lambda a: a[0])
            self.una = (filas[0][0], filas[0][1], filas[0][2]) if filas else None

        elif "FROM HUB_REGISTROKILOMETROS" in q:
            desde, auto = params
            filas = sorted((k for k in base.km if k[3] == auto),
                           key=lambda k: k[1], reverse=True)
            if filas:
                recientes = [k for k in filas if k[1] >= desde]
                self.una = (filas[0][0], filas[0][1], len(recientes))

        elif "FROM REPORTESSERVICIO" in q:
            yo = params[0]
            filas = [r for r in base.reportes
                     if r[4] == yo and r[3] == "Borrador" and not r[5]]
            if filas:
                filas.sort(key=lambda r: (r[2], r[6]), reverse=True)
                self.una = (filas[0][0], filas[0][1], len(filas))

        elif "FROM HUB_OXXOGASTICKETS" in q:
            yo = params[0]
            total = sum(1 for t in base.tickets
                        if t[1] == yo and t[2] is None)
            self.una = (total,)

        elif "FROM HUB_USERS" in q:
            self.una = (base.nombre,)

        elif "FROM INDICEMATERIALES" in q:
            corte = params[0]
            filas = [m for m in base.materiales
                     if m[1] == 0 and m[2] < corte]
            if filas:
                self.una = (len(filas), min(m[2] for m in filas))

        else:
            raise AssertionError(f"SQL inesperado: {q}")

    def fetchone(self):
        return self.una

    def fetchall(self):
        return []

    def close(self):
        pass


class ConexionFalsa:
    def __init__(self, base):
        self.base = base

    def cursor(self, *args, **kwargs):
        return CursorFalso(self.base)


def responder(base, usuario_id=YO):
    return wa_pendientes.resumen(usuario_id, conn=ConexionFalsa(base))


class ResumenPendientes(unittest.TestCase):
    def setUp(self):
        self.base = BaseFalsa()

    def con_todo(self):
        """Vales + lectura de km faltante + reporte en borrador + ticket."""
        self.base.vales = [
            (101, YO, "GENERADO", datetime(2026, 11, 20, 9, 0)),
            (102, YO, "GENERADO", datetime(2026, 11, 26, 9, 0)),
            (103, YO, "GENERADO", datetime(2026, 11, 26, 8, 0)),
        ]
        self.base.comprobantes = {103}          # este ya tiene comprobante
        self.base.autos = [(5, "Nissan Versa", "ABC-123", YO)]
        self.base.km = [(179000, SEMANA_PASADA, YO, 5)]
        self.base.reportes = [
            ("R-900", "Fersinsa", datetime(2026, 11, 25, 12, 0), "Borrador",
             YO, 0, 55),
        ]
        self.base.tickets = [(1, YO, None), (2, YO, 101)]

    def test_usuario_con_vales_km_y_reporte(self):
        self.con_todo()
        r = responder(self.base)
        self.assertIn("2 vales sin comprobante", r)
        self.assertIn("el más viejo, 20 nov", r)
        self.assertIn("falta la lectura de la semana de Nissan Versa "
                      "(ABC-123)", r)
        self.assertIn("1 reporte en borrador", r)
        self.assertIn("R-900", r)
        self.assertIn("Fersinsa", r)
        self.assertIn("1 ticket sin vale", r)
        self.assertNotIn("cotización", r)

    def test_solo_vales(self):
        self.base.vales = [(101, YO, "GENERADO", datetime(2026, 11, 26, 9, 0))]
        r = responder(self.base)
        self.assertIn("1 vale sin comprobante", r)
        self.assertNotIn("No tienes pendientes", r)
        self.assertNotIn("lectura de la semana", r)
        self.assertNotIn("reporte", r)
        self.assertNotIn("ticket", r)

    def test_todo_vacio(self):
        self.assertEqual(responder(self.base), wa_pendientes.SIN_PENDIENTES)

    def test_cotizaciones_solo_para_autorizado(self):
        viejas = [now_mx() - timedelta(days=20), now_mx() - timedelta(days=10)]
        self.base.materiales = [(1329, 0, viejas[0]), (1330, 0, viejas[1])]
        esperada = (f"la más vieja, {viejas[0].day} "
                    f"{wa_pendientes.MESES[viejas[0].month - 1]}")

        sin_permiso = responder(self.base, YO)        # 7 no esta en la lista
        self.assertNotIn("cotización", sin_permiso)

        self.base.config = json.dumps([AUTORIZADO])
        con_permiso = responder(self.base, AUTORIZADO)
        self.assertIn("2 cotizaciones sin seguimiento", con_permiso)
        self.assertIn(esperada, con_permiso)

    def test_error_de_una_consulta_no_rompe_el_resto(self):
        self.con_todo()
        self.base.errores = ["REPORTESSERVICIO"]
        r = responder(self.base)
        self.assertIn("2 vales sin comprobante", r)
        self.assertIn("lectura de la semana", r)
        self.assertNotIn("reporte", r)

    def test_recorte_a_800(self):
        self.con_todo()
        self.base.reportes = [
            ("R-901", "X" * 900, datetime(2026, 11, 25, 12, 0), "Borrador",
             YO, 0, 56),
        ]
        r = responder(self.base)
        self.assertLessEqual(len(r), wa_pendientes.LIMITE)
        self.assertIn("más", r)
        self.assertIn("2 vales sin comprobante", r)


if __name__ == "__main__":
    unittest.main()
