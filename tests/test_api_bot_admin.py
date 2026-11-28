"""
tests/test_api_bot_admin.py — Preguntas y métricas del bot
==========================================================
Sin SQL Server ni servidor HTTP: se importa `panel.api_bot_admin` dentro de
`setUpModule` (igual que `test_api.py`) y se doblan las funciones de BD y
`wa_metricas.resumen`.

Ejecución:  python tests/test_api_bot_admin.py
"""
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

api = None
wa_metricas = None
USER = {"id": 1, "email": "ana@ecc-sa.com.mx", "nombre": "Ana",
        "perms": {"AccesoConfiguracion": True}}


def setUpModule():
    global api, wa_metricas
    import tempfile
    raiz = tempfile.mkdtemp(prefix="panel_api_bot_admin_")
    os.environ.setdefault("WORKERS_DATA_DIR", os.path.join(raiz, "data"))
    from panel import api_bot_admin as modulo
    import wa_metricas as metricas
    api = modulo
    wa_metricas = metricas


def _handler(query=""):
    return types.SimpleNamespace(
        path=f"/api/panel/bot/preguntas{query}" if query else "/api/panel/bot/preguntas")


class _Dobles(unittest.TestCase):
    """Guarda y restaura todo lo que cada prueba sustituye."""

    def setUp(self):
        self._guardados = []
        self.sql = []
        self.escrito = []
        self.filas = []
        self.afectadas = 1
        self.doblar(api._api, "_sesion", lambda _h: (USER, None))
        self.doblar(api, "_rows", self._rows)
        self.doblar(api, "_execute", self._execute)
        self.doblar(api.db, "log_activity", lambda *a: True)
        self.doblar(wa_metricas, "resumen", self._resumen)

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

    def _resumen(self, dias=7, conn=None):
        self.dias_pedidos = dias
        return {
            "preguntas": 10, "respondidas": 7, "escaladas": 2,
            "ia_ok": 5, "ia_error": 3,
            "por_dia": [{"dia": "2026-11-27", "preguntas": 4}],
            "por_usuario": [{"nombre": "Ana", "preguntas": 6}],
        }


class PreguntasTest(_Dobles):
    def test_lista_sin_respuesta_por_defecto(self):
        self.filas = [{
            "Id": 5, "ChatId": "52181@lid", "IdUsuario": 7,
            "Pregunta": "¿A qué hora abren?", "Respuesta": "",
            "Resuelta": False, "Fecha": None, "Modo": "ia",
            "Usuario": "Ana",
        }]
        codigo, datos = api._preguntas(_handler(), {}, {})
        self.assertEqual(codigo, 200, datos)
        self.assertEqual(datos["estado"], "sin_respuesta")
        self.assertEqual(datos["total"], 1)
        item = datos["items"][0]
        self.assertEqual(item["usuario"], "Ana")
        self.assertEqual(item["pregunta"], "¿A qué hora abren?")
        self.assertIs(item["resuelta"], False)
        sql, params = self.sql[0]
        self.assertIn("ISNULL(p.Resuelta, 0) = 0", sql)
        self.assertEqual(params, (50,))

    def test_lista_todas_y_limite_acotado(self):
        codigo, datos = api._preguntas(
            _handler("?estado=todas&limite=999"), {}, {})
        self.assertEqual(codigo, 200, datos)
        sql, params = self.sql[0]
        self.assertNotIn("ISNULL(p.Resuelta, 0) = 0", sql)
        self.assertEqual(params, (200,))
        self.assertEqual(datos["estado"], "todas")

    def test_estado_invalido_400(self):
        codigo, datos = api._preguntas(
            _handler("?estado=basura"), {}, {})
        self.assertEqual(codigo, 400)
        self.assertIn("sin_respuesta", datos["error"])
        self.assertEqual(self.sql, [])

    def test_error_de_bd_500(self):
        def revienta(*_a, **_k):
            raise RuntimeError("sin SQL")
        self.doblar(api, "_rows", revienta)
        codigo, datos = api._preguntas(_handler(), {}, {})
        self.assertEqual(codigo, 500)
        self.assertIn("No se pudieron leer", datos["error"])


class AccionTest(_Dobles):
    def test_resolver_guarda_la_respuesta(self):
        codigo, datos = api._accion(
            None, {"id": "5"}, {"accion": "resolver", "respuesta": "A las 9"})
        self.assertEqual(codigo, 200, datos)
        self.assertEqual(datos, {"ok": True, "id": 5, "accion": "resolver"})
        sql, params = self.escrito[0]
        self.assertIn("Respuesta = %s", sql)
        self.assertEqual(params, ("A las 9", 5))

    def test_resolver_sin_respuesta_conserva_la_anterior(self):
        codigo, _datos = api._accion(
            None, {"id": "5"}, {"accion": "resolver"})
        self.assertEqual(codigo, 200)
        sql, params = self.escrito[0]
        self.assertNotIn("Respuesta = %s", sql)
        self.assertEqual(params, (5,))

    def test_descartar_marca_resuelta(self):
        codigo, datos = api._accion(
            None, {"id": 9}, {"accion": "descartar"})
        self.assertEqual(codigo, 200, datos)
        sql, params = self.escrito[0]
        self.assertIn("SET Resuelta = 1", sql)
        self.assertEqual(params, (9,))

    def test_id_invalido_400(self):
        for identificador in ("", "abc", "0", "-3"):
            codigo, datos = api._accion(
                None, {"id": identificador}, {"accion": "resolver"})
            self.assertEqual(codigo, 400, (identificador, datos))
        self.assertEqual(self.escrito, [])

    def test_accion_invalida_400(self):
        codigo, datos = api._accion(None, {"id": "5"}, {"accion": "borrar"})
        self.assertEqual(codigo, 400)
        self.assertIn("resolver", datos["error"])

    def test_pregunta_inexistente_404(self):
        self.afectadas = 0
        codigo, datos = api._accion(
            None, {"id": "5"}, {"accion": "resolver"})
        self.assertEqual(codigo, 404)
        self.assertIn("ya no existe", datos["error"])


class MetricasTest(_Dobles):
    def test_resumen_con_dias(self):
        codigo, datos = api._metricas(
            _handler("?dias=14"), {}, {})
        self.assertEqual(codigo, 200, datos)
        self.assertEqual(self.dias_pedidos, 14)
        self.assertEqual(datos["dias"], 14)
        self.assertEqual(datos["preguntas"], 10)
        self.assertEqual(datos["por_dia"][0]["dia"], "2026-11-27")

    def test_dias_se_acota(self):
        api._metricas(_handler("?dias=999"), {}, {})
        self.assertEqual(self.dias_pedidos, 90)
        api._metricas(_handler("?dias=abc"), {}, {})
        self.assertEqual(self.dias_pedidos, 7)

    def test_resumen_que_revienta_devuelve_ceros(self):
        def revienta(dias=7, conn=None):
            raise RuntimeError("sin SQL")
        self.doblar(wa_metricas, "resumen", revienta)
        codigo, datos = api._metricas(_handler(), {}, {})
        self.assertEqual(codigo, 200, datos)
        self.assertEqual(datos["preguntas"], 0)
        self.assertEqual(datos["por_dia"], [])


class PermisoTest(_Dobles):
    def test_sin_permiso_403_en_las_tres_rutas(self):
        self.doblar(api._api, "_sesion", lambda _h: (
            None, (403, {"error": "Tu usuario no tiene el permiso "
                                  "AccesoConfiguracion para usar el panel."})))
        for funcion, params, cuerpo in (
                (api._preguntas, {}, {}),
                (api._accion, {"id": "5"}, {"accion": "resolver"}),
                (api._metricas, {}, {})):
            codigo, datos = funcion(None, params, cuerpo)
            self.assertEqual(codigo, 403, funcion.__name__)
            self.assertIn("AccesoConfiguracion", datos["error"])
        self.assertEqual(self.sql, [])
        self.assertEqual(self.escrito, [])

    def test_sin_sesion_401(self):
        self.doblar(api._api, "_sesion", lambda _h: (
            None, (401, {"error": "Sin sesión."})))
        codigo, _datos = api._preguntas(None, {}, {})
        self.assertEqual(codigo, 401)


if __name__ == "__main__":
    unittest.main(verbosity=2)
