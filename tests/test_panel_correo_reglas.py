"""
tests/test_panel_correo_reglas.py — Reglas de correo del bot (panel)
====================================================================
Sin SQL Server ni servidor HTTP: se importa `panel.api_correo_reglas` dentro de
`setUpModule` y se doblan `_rows` / `_execute` y la sesión.

Casos: lista, cancelar, doble cancelar, sin permiso, migración ausente y tabla
inexistente. Si la migración 0059 no se aplicó, la lista devuelve
`disponible:false` y nunca 500.

Ejecución:  python tests/test_panel_correo_reglas.py
"""
import datetime
import os
import sys
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

api = None
USER = {
    "id": 7, "email": "ana@ecc-sa.com.mx", "nombre": "Ana",
    "perms": {"AccesoConfiguracion": True, "AccesoUsuarios": True},
}


def setUpModule():
    global api
    import tempfile
    raiz = tempfile.mkdtemp(prefix="panel_correo_reglas_")
    os.environ.setdefault("WORKERS_DATA_DIR", os.path.join(raiz, "data"))
    from panel import api_correo_reglas as modulo
    api = modulo


def _handler():
    return types.SimpleNamespace(path="/api/panel/bot/correo-reglas")


class _Dobles(unittest.TestCase):
    """Guarda y restaura todo lo que cada prueba sustituye."""

    def setUp(self):
        self._guardados = []
        self.sql = []
        self.escrito = []
        self.filas = []
        self.afectadas = 1
        self.migrada = True
        self.tabla = True
        self.usuario = dict(USER)
        self.doblar(api._api, "_sesion", lambda _h: (self.usuario, None))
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
        if "sys.columns" in query:
            return [{"existe": 1}] if self.migrada and self.tabla else []
        if not self.tabla:
            raise RuntimeError("Invalid object name 'dbo.HUB_MailboxReglas'")
        return self.filas

    def _execute(self, query, params=()):
        self.escrito.append((query, params))
        return self.afectadas


class ListaTest(_Dobles):
    def test_lista_reglas_notificar_wa(self):
        creado = datetime.datetime(2026, 11, 30, 9, 15)
        self.filas = [{
            "Id": 5, "IdUsuario": 7, "Campo": "FROM",
            "Operador": "CONTIENE", "Valor": "proveedor@ejemplo.com",
            "Etiqueta": "", "LimiteEjecuciones": 1,
            "Expira": datetime.datetime(2026, 12, 1, 0, 0),
            "Activa": True, "Creado": creado, "VecesEjecutada": 2,
            "UltimaEjecucion": None, "Usuario": "Ana",
        }]

        codigo, datos = api._lista(_handler(), {}, {})

        self.assertEqual(codigo, 200, datos)
        self.assertIs(datos["disponible"], True)
        self.assertEqual(datos["total"], 1)
        item = datos["items"][0]
        self.assertEqual(item["usuario"], "Ana")
        self.assertEqual(item["valor"], "proveedor@ejemplo.com")
        self.assertEqual(item["limite_ejecuciones"], 1)
        self.assertEqual(item["expira"], "2026-12-01T00:00:00")
        self.assertIs(item["activa"], True)
        self.assertEqual(item["creado"], "2026-11-30T09:15:00")
        self.assertEqual(item["veces_ejecutada"], 2)
        self.assertIsNone(item["ultima_ejecucion"])

        consulta, params = self.sql[-1]
        self.assertIn("r.Accion = %s", consulta)
        self.assertEqual(params, (api.LIMITE_MAX, api.ACCION_WA))

    def test_migracion_ausente_devuelve_lista_vacia(self):
        self.migrada = False

        codigo, datos = api._lista(_handler(), {}, {})

        self.assertEqual(codigo, 200, datos)
        self.assertEqual(datos, {"items": [], "disponible": False})
        self.assertEqual(len(self.sql), 1)
        self.assertIn("sys.columns", self.sql[0][0])

    def test_tabla_inexistente_no_revienta(self):
        self.tabla = False

        codigo, datos = api._lista(_handler(), {}, {})

        self.assertEqual(codigo, 200, datos)
        self.assertEqual(datos["items"], [])
        self.assertIs(datos["disponible"], False)


class CancelarTest(_Dobles):
    def test_cancelar_apaga_la_regla(self):
        self.filas = [{"Id": 5, "Accion": "NOTIFICAR_WA", "Activa": True}]

        codigo, datos = api._cancelar(
            None, {"id": "5"}, {})

        self.assertEqual(codigo, 200, datos)
        self.assertEqual(datos, {"ok": True, "id": 5, "activa": False})
        consulta, params = self.escrito[0]
        self.assertIn("SET Activa = 0", consulta)
        self.assertIn("Activa = 1", consulta)
        self.assertEqual(params, (5,))

    def test_doble_cancelar_devuelve_409(self):
        self.filas = [{"Id": 5, "Accion": "NOTIFICAR_WA", "Activa": False}]

        codigo, datos = api._cancelar(None, {"id": "5"}, {})

        self.assertEqual(codigo, 409, datos)
        self.assertIn("ya está apagada", datos["error"])
        self.assertEqual(self.escrito, [])

    def test_cancelar_inexistente_404(self):
        self.filas = []

        codigo, datos = api._cancelar(None, {"id": "5"}, {})

        self.assertEqual(codigo, 404, datos)
        self.assertEqual(self.escrito, [])

    def test_cancelar_otra_accion_404(self):
        self.filas = [{"Id": 5, "Accion": "ARCHIVAR", "Activa": True}]

        codigo, datos = api._cancelar(None, {"id": "5"}, {})

        self.assertEqual(codigo, 404, datos)
        self.assertEqual(self.escrito, [])

    def test_id_invalido_400(self):
        for identificador in ("", "abc", "0", "-3"):
            codigo, datos = api._cancelar(
                None, {"id": identificador}, {})
            self.assertEqual(codigo, 400, (identificador, datos))
        self.assertEqual(self.escrito, [])

    def test_sin_tabla_devuelve_404_no_500(self):
        self.tabla = False

        codigo, datos = api._cancelar(None, {"id": "5"}, {})

        self.assertEqual(codigo, 404, datos)


class PermisoTest(_Dobles):
    def test_sin_permiso_403(self):
        self.usuario = {
            "id": 7, "email": "ana@ecc-sa.com.mx", "nombre": "Ana",
            "perms": {"AccesoConfiguracion": True},
        }

        for funcion, params, cuerpo in (
                (api._lista, {}, {}),
                (api._cancelar, {"id": "5"}, {})):
            codigo, datos = funcion(None, params, cuerpo)
            self.assertEqual(codigo, 403, funcion.__name__)
            self.assertIn("AccesoUsuarios", datos["error"])

        self.assertEqual(self.sql, [])
        self.assertEqual(self.escrito, [])

    def test_sin_sesion_401(self):
        self.doblar(api._api, "_sesion", lambda _h: (
            None, (401, {"error": "Sin sesión. Inicia sesión de nuevo."})))

        codigo, _datos = api._lista(None, {}, {})

        self.assertEqual(codigo, 401)


if __name__ == "__main__":
    unittest.main(verbosity=2)
