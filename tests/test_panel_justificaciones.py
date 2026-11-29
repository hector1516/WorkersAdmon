"""
tests/test_panel_justificaciones.py — Justificaciones de asistencia del bot
===========================================================================
Sin SQL Server ni servidor HTTP: se importa `panel.api_bot_asistencia` dentro
de `setUpModule` (igual que `test_api_bot_admin.py`) y se doblan las funciones
de BD y la sesión.

Cubre: lista por estado, resumen, aprobar, rechazar, doble resolución, carrera
entre dos administradores y falta de permiso.

Ejecución:  python tests/test_panel_justificaciones.py
"""
import os
import sys
import types
import unittest
import datetime

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

api = None
USER = {"id": 1, "email": "ana@ecc-sa.com.mx", "nombre": "Ana",
        "perms": {"AccesoConfiguracion": True, "AccesoUsuarios": True}}


def setUpModule():
    global api
    import tempfile
    raiz = tempfile.mkdtemp(prefix="panel_justificaciones_")
    os.environ.setdefault("WORKERS_DATA_DIR", os.path.join(raiz, "data"))
    from panel import api_bot_asistencia as modulo
    api = modulo


def _handler(query=""):
    return types.SimpleNamespace(
        path=("/api/panel/bot/justificaciones" + query) if query
        else "/api/panel/bot/justificaciones")


class _Dobles(unittest.TestCase):
    """Guarda y restaura todo lo que cada prueba sustituye."""

    def setUp(self):
        self._guardados = []
        self.sql = []
        self.escrito = []
        self.filas = []
        self.afectadas = 1
        self.doblar(api._api, "_sesion", lambda _h: (dict(USER), None))
        self.doblar(api, "_rows", self._rows)
        self.doblar(api, "_execute", self._execute)
        self.doblar(api.db, "log_activity", lambda *a: True)

    def tearDown(self):
        for obj, nombre, original in reversed(self._guardados):
            setattr(obj, nombre, original)

    def doblar(self, obj, nombre, valor):
        self._guardados.append((obj, nombre, getattr(obj, nombre)))
        setattr(obj, nombre, valor)

    def _rows(self, query, params=()):
        self.sql.append((query, params))
        return self.filas

    def _execute(self, query, params=()):
        self.escrito.append((query, params))
        return self.afectadas


class ListaTest(_Dobles):
    def test_lista_pendientes_por_defecto(self):
        self.filas = [{
            "Id": 5, "IdUsuario": 7, "Fecha": datetime.date(2026, 11, 27),
            "Tipo": "RETARDO",
            "Motivo": "Se me fue el camión", "Estado": "PENDIENTE",
            "Origen": "WHATSAPP", "IdAprobador": None,
            "FechaSolicitud": datetime.datetime(2026, 11, 27, 10, 0, 0),
            "FechaResolucion": None,
            "Observaciones": None, "Usuario": "Ana", "Aprobador": None,
        }]
        codigo, datos = api._justificaciones(_handler(), {}, {})
        self.assertEqual(codigo, 200, datos)
        self.assertEqual(datos["estado"], "PENDIENTE")
        self.assertEqual(datos["total"], 1)
        item = datos["items"][0]
        self.assertEqual(item["id"], 5)
        self.assertEqual(item["usuario"], "Ana")
        self.assertEqual(item["tipo"], "RETARDO")
        self.assertEqual(item["motivo"], "Se me fue el camión")
        self.assertEqual(item["estado"], "PENDIENTE")
        self.assertEqual(item["origen"], "WHATSAPP")
        self.assertEqual(item["fecha"], "2026-11-27")
        self.assertEqual(item["creado"], "2026-11-27T10:00:00")

        sql, params = self.sql[0]
        self.assertIn("WHERE j.Estado = %s", sql)
        self.assertEqual(params, (100, "PENDIENTE"))

    def test_todas_sin_filtro_y_limite_acotado(self):
        codigo, datos = api._justificaciones(
            _handler("?estado=todas&limite=999"), {}, {})
        self.assertEqual(codigo, 200, datos)
        self.assertEqual(datos["estado"], "TODAS")
        sql, params = self.sql[0]
        self.assertNotIn("WHERE j.Estado = %s", sql)
        self.assertEqual(params, (200,))

    def test_estado_invalido_400(self):
        codigo, datos = api._justificaciones(
            _handler("?estado=QUIZA"), {}, {})
        self.assertEqual(codigo, 400)
        self.assertIn("PENDIENTE", datos["error"])
        self.assertEqual(self.sql, [])

    def test_error_de_bd_500(self):
        def revienta(*_a, **_k):
            raise RuntimeError("sin SQL")
        self.doblar(api, "_rows", revienta)
        codigo, datos = api._justificaciones(_handler(), {}, {})
        self.assertEqual(codigo, 500)
        self.assertIn("No se pudieron leer", datos["error"])


class ResolverTest(_Dobles):
    def setUp(self):
        super().setUp()
        self.filas = [{"Id": 5, "Estado": "PENDIENTE"}]

    def test_aprobar_con_nota(self):
        codigo, datos = api._resolver(
            None, {"id": "5"},
            {"estado": "APROBADA", "nota": "Llegó tarde por el tráfico"})
        self.assertEqual(codigo, 200, datos)
        self.assertEqual(datos, {"ok": True, "id": 5, "estado": "APROBADA"})
        sql, params = self.escrito[0]
        self.assertIn("IdAprobador = %s", sql)
        self.assertIn("FechaResolucion = GETDATE()", sql)
        self.assertIn("Estado = 'PENDIENTE'", sql)
        self.assertEqual(params, ("APROBADA", 1, "Llegó tarde por el tráfico",
                                  5))

    def test_rechazar_sin_nota_guarda_null(self):
        codigo, datos = api._resolver(
            None, {"id": "5"}, {"estado": "rechazada"})
        self.assertEqual(codigo, 200, datos)
        self.assertEqual(datos["estado"], "RECHAZADA")
        _sql, params = self.escrito[0]
        self.assertEqual(params, ("RECHAZADA", 1, None, 5))

    def test_nota_se_recorta(self):
        api._resolver(None, {"id": "5"},
                      {"estado": "APROBADA", "nota": "x" * 900})
        _sql, params = self.escrito[0]
        self.assertEqual(len(params[2]), 500)

    def test_no_permite_cambiar_una_ya_resuelta(self):
        self.filas = [{"Id": 5, "Estado": "APROBADA"}]
        codigo, datos = api._resolver(
            None, {"id": "5"}, {"estado": "RECHAZADA"})
        self.assertEqual(codigo, 409)
        self.assertIn("ya fue resuelta", datos["error"])
        self.assertEqual(self.escrito, [])

    def test_carrera_entre_dos_administradores(self):
        self.afectadas = 0
        codigo, datos = api._resolver(
            None, {"id": "5"}, {"estado": "APROBADA"})
        self.assertEqual(codigo, 409)
        self.assertIn("otra persona", datos["error"])

    def test_justificacion_inexistente_404(self):
        self.filas = []
        codigo, datos = api._resolver(
            None, {"id": "5"}, {"estado": "APROBADA"})
        self.assertEqual(codigo, 404)
        self.assertIn("ya no existe", datos["error"])
        self.assertEqual(self.escrito, [])

    def test_id_invalido_400(self):
        for identificador in ("", "abc", "0", "-3"):
            codigo, datos = api._resolver(
                None, {"id": identificador}, {"estado": "APROBADA"})
            self.assertEqual(codigo, 400, (identificador, datos))
        self.assertEqual(self.escrito, [])

    def test_estado_invalido_400(self):
        for estado in ("", "PENDIENTE", "borrar"):
            codigo, datos = api._resolver(
                None, {"id": "5"}, {"estado": estado})
            self.assertEqual(codigo, 400, (estado, datos))
        self.assertEqual(self.escrito, [])


class ResumenTest(_Dobles):
    def test_conteos_por_estado(self):
        self.filas = [
            {"Estado": "PENDIENTE", "Total": 3},
            {"Estado": "APROBADA", "Total": 2},
            {"Estado": "RECHAZADA", "Total": 1},
        ]
        codigo, datos = api._resumen(_handler(), {}, {})
        self.assertEqual(codigo, 200, datos)
        self.assertEqual(datos, {"pendientes": 3, "aprobadas": 2,
                                 "rechazadas": 1, "total": 6})

    def test_estado_desconocido_no_suma(self):
        self.filas = [{"Estado": "OTRO", "Total": 9}]
        _codigo, datos = api._resumen(_handler(), {}, {})
        self.assertEqual(datos["total"], 0)

    def test_error_de_bd_500(self):
        def revienta(*_a, **_k):
            raise RuntimeError("sin SQL")
        self.doblar(api, "_rows", revienta)
        codigo, datos = api._resumen(_handler(), {}, {})
        self.assertEqual(codigo, 500)
        self.assertIn("resumen", datos["error"])


class PermisoTest(_Dobles):
    def test_sin_permiso_de_administracion_403(self):
        sin_admin = dict(USER)
        sin_admin["perms"] = {"AccesoConfiguracion": True}
        self.doblar(api._api, "_sesion", lambda _h: (sin_admin, None))
        for funcion, params, cuerpo in (
                (api._justificaciones, {}, {}),
                (api._resolver, {"id": "5"}, {"estado": "APROBADA"}),
                (api._resumen, {}, {})):
            codigo, datos = funcion(None, params, cuerpo)
            self.assertEqual(codigo, 403, funcion.__name__)
            self.assertIn("administrador", datos["error"])
        self.assertEqual(self.sql, [])
        self.assertEqual(self.escrito, [])

    def test_sin_sesion_401(self):
        self.doblar(api._api, "_sesion", lambda _h: (
            None, (401, {"error": "Sin sesión. Inicia sesión de nuevo."})))
        codigo, _datos = api._justificaciones(None, {}, {})
        self.assertEqual(codigo, 401)
        self.assertEqual(self.sql, [])

    def test_usuario_sin_id_no_aprueba(self):
        sin_id = dict(USER)
        sin_id.pop("id")
        self.doblar(api._api, "_sesion", lambda _h: (sin_id, None))
        codigo, datos = api._resolver(
            None, {"id": "5"}, {"estado": "APROBADA"})
        self.assertEqual(codigo, 403)
        self.assertIn("identificador", datos["error"])
        self.assertEqual(self.escrito, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
