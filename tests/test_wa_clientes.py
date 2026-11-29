"""
Pruebas de los clientes por teléfono de WhatsApp (wa_clientes.py).

No toca SQL Server: la conexión es un doble con respuestas guionadas por
consulta. Se vigila que:

  · el teléfono se normalice a los últimos 10 dígitos;
  · un alta válida inserte y normalice;
  · un cliente que no existe en `Clientes` no se vincule;
  · un teléfono de otro cliente no se robe;
  · desvincular borre y cuente las filas;
  · nada lance cuando la base falla.

    python -m unittest tests.test_wa_clientes -v
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_clientes  # noqa: E402


class CursorFalso:
    def __init__(self, conn):
        self.conn = conn
        self.filas = []
        self.rowcount = 0

    def execute(self, sql, params=None):
        self.conn.ejecutados.append((sql, params))
        self.filas, self.rowcount = self.conn.resolver(sql, params)

    def fetchone(self):
        return self.filas[0] if self.filas else None

    def fetchall(self):
        return list(self.filas)

    def __enter__(self):
        return self

    def __exit__(self, *_excepcion):
        return False

    def close(self):
        return None


class ConexionFalsa:
    """Conexión con un guion: (trozo de SQL → filas, rowcount)."""

    def __init__(self, guion=None):
        self.guion = list(guion or [])
        self.ejecutados = []
        self.commits = 0
        self.rollbacks = 0
        self._falla = False

    def fallar(self):
        self._falla = True

    def resolver(self, sql, params):
        if self._falla:
            raise RuntimeError("base caída")
        for aguja, filas, rowcount in self.guion:
            if aguja in sql:
                return list(filas), rowcount
        return [], 1 if sql.strip().upper().startswith("DELETE") else 0

    def cursor(self, as_dict=False):
        if self._falla:
            raise RuntimeError("base caída")
        return CursorFalso(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


def sqls(conn):
    return [" ".join(sql.split()).upper() for sql, _ in conn.ejecutados]


class Normalizacion(unittest.TestCase):
    def test_deja_los_ultimos_diez_digitos(self):
        self.assertEqual(wa_clientes.normalizar("5218123211516@c.us"),
                         "8123211516")
        self.assertEqual(wa_clientes.normalizar("+52 1 (81) 2345-6789"),
                         "8123456789")
        self.assertEqual(wa_clientes.normalizar("8123211516"), "8123211516")

    def test_rechaza_lo_que_no_es_telefono(self):
        self.assertEqual(wa_clientes.normalizar("12345"), "")
        self.assertEqual(wa_clientes.normalizar(""), "")
        self.assertEqual(wa_clientes.normalizar(None), "")


class PorTelefono(unittest.TestCase):
    def test_devuelve_el_cliente_vinculado(self):
        conn = ConexionFalsa([("FROM HUB_ClientesWhatsapp",
                               [{"IdCliente": "0123", "Telefono": "8123211516",
                                 "Contacto": "Ana", "Nombre": "ACME"}], 1)])
        cliente = wa_clientes.por_telefono("5218123211516", conn=conn)
        self.assertEqual(cliente, {"id": "0123", "nombre": "ACME",
                                   "contacto": "Ana",
                                   "telefono": "8123211516"})
        self.assertIn("RIGHT(W.TELEFONO, 10)", sqls(conn)[0])

    def test_numero_desconocido_devuelve_none(self):
        conn = ConexionFalsa()
        self.assertIsNone(wa_clientes.por_telefono("8123211516", conn=conn))

    def test_sin_base_no_lanza(self):
        conn = ConexionFalsa()
        conn.fallar()
        self.assertIsNone(wa_clientes.por_telefono("8123211516", conn=conn))


class Alta(unittest.TestCase):
    def _guion(self, cliente=True, otro=None, existente=None):
        return [
            ("FROM Clientes WHERE",
             [{"Cliente": "ACME"}] if cliente else [], 1),
            ("IdCliente <> %s", [{"IdCliente": "9999"}] if otro else [], 1),
            ("SELECT TOP 1 Id FROM HUB_ClientesWhatsapp",
             [{"Id": 7}] if existente else [], 1),
        ]

    def test_alta_valida_inserta_y_normaliza(self):
        conn = ConexionFalsa(self._guion())
        resultado = wa_clientes.vincular("0123", "+52 1 81 2345 6789",
                                         "Ana", conn=conn)
        self.assertTrue(resultado["ok"])
        self.assertEqual(resultado["telefono"], "8123456789")
        self.assertEqual(resultado["nombre"], "ACME")
        self.assertEqual(conn.commits, 1)
        self.assertTrue(any(s.startswith("INSERT INTO HUB_CLIENTESWHATSAPP")
                            for s in sqls(conn)))

    def test_repetir_el_vinculo_actualiza_en_vez_de_insertar(self):
        conn = ConexionFalsa(self._guion(existente=True))
        resultado = wa_clientes.vincular("0123", "8123211516", conn=conn)
        self.assertTrue(resultado["ok"])
        self.assertTrue(any(s.startswith("UPDATE HUB_CLIENTESWHATSAPP")
                            for s in sqls(conn)))
        self.assertFalse(any(s.startswith("INSERT INTO HUB_CLIENTESWHATSAPP")
                             for s in sqls(conn)))

    def test_cliente_inexistente_no_vincula(self):
        conn = ConexionFalsa(self._guion(cliente=False))
        resultado = wa_clientes.vincular("9999", "8123211516", conn=conn)
        self.assertFalse(resultado["ok"])
        self.assertEqual(resultado["motivo"], "cliente_inexistente")
        self.assertEqual(conn.commits, 0)
        self.assertFalse(any(s.startswith("INSERT") for s in sqls(conn)))

    def test_telefono_de_otro_cliente_no_se_roba(self):
        conn = ConexionFalsa(self._guion(otro=True))
        resultado = wa_clientes.vincular("0123", "8123211516", conn=conn)
        self.assertFalse(resultado["ok"])
        self.assertEqual(resultado["motivo"], "telefono_en_uso")
        self.assertEqual(conn.commits, 0)

    def test_telefono_invalido_no_toca_la_base(self):
        conn = ConexionFalsa()
        resultado = wa_clientes.vincular("0123", "123", conn=conn)
        self.assertFalse(resultado["ok"])
        self.assertEqual(resultado["motivo"], "telefono_invalido")
        self.assertEqual(conn.ejecutados, [])

    def test_sin_base_no_lanza(self):
        conn = ConexionFalsa()
        conn.fallar()
        resultado = wa_clientes.vincular("0123", "8123211516", conn=conn)
        self.assertFalse(resultado["ok"])
        self.assertEqual(resultado["motivo"], "sin_base")


class Baja(unittest.TestCase):
    def test_desvincular_borra_el_telefono(self):
        conn = ConexionFalsa()
        resultado = wa_clientes.desvincular("0123", "5218123211516", conn=conn)
        self.assertTrue(resultado["ok"])
        self.assertEqual(resultado["filas"], 1)
        self.assertEqual(conn.commits, 1)
        self.assertTrue(sqls(conn)[0].startswith("DELETE FROM"))
        self.assertIn("TELEFONO", sqls(conn)[0])

    def test_sin_base_no_lanza(self):
        conn = ConexionFalsa()
        conn.fallar()
        resultado = wa_clientes.desvincular("0123", conn=conn)
        self.assertFalse(resultado["ok"])
        self.assertEqual(resultado["filas"], 0)


class Listado(unittest.TestCase):
    def test_devuelve_los_vinculos(self):
        conn = ConexionFalsa([("FROM HUB_ClientesWhatsapp",
                               [{"IdCliente": "0123", "Telefono": "8123211516",
                                 "Contacto": "Ana", "Activo": 1,
                                 "Nombre": "ACME",
                                 "FechaActualizado": None}], 1)])
        items = wa_clientes.listar(conn=conn)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], "0123")
        self.assertTrue(items[0]["activo"])

    def test_sin_base_devuelve_lista_vacia(self):
        conn = ConexionFalsa()
        conn.fallar()
        self.assertEqual(wa_clientes.listar(conn=conn), [])


# ── endpoints del panel ──────────────────────────────────────────────────────
class HandlerFalso:
    def __init__(self, path="/api/panel/bot/clientes", headers=None):
        self.path = path
        self.headers = headers or {}


class WaFalso:
    def __init__(self, vinculo=None, borrado=None):
        self.vinculo = vinculo or {"ok": True, "id": "0123", "nombre": "ACME",
                                   "telefono": "8123211516", "contacto": ""}
        self.borrado = borrado or {"ok": True, "filas": 1}
        self.llamadas = []

    def listar(self):
        return [{"id": "0123", "nombre": "ACME", "contacto": "",
                 "telefono": "8123211516", "activo": True}]

    def vincular(self, id_cliente, telefono, contacto=None):
        self.llamadas.append(("vincular", id_cliente, telefono, contacto))
        return self.vinculo

    def desvincular(self, id_cliente, telefono=None):
        self.llamadas.append(("desvincular", id_cliente, telefono))
        return self.borrado


try:
    from panel import api_bot_clientes as endpoint
    ENDPOINT_DISPONIBLE = True
except Exception:                                    # pragma: no cover
    endpoint = None
    ENDPOINT_DISPONIBLE = False


@unittest.skipUnless(ENDPOINT_DISPONIBLE, "panel no importable en este equipo")
class Endpoints(unittest.TestCase):
    def setUp(self):
        self._sesion = endpoint._sesion
        self._csrf = endpoint._csrf_ok
        self._wa = endpoint._wa
        self._log = endpoint._log
        endpoint._sesion = lambda handler: ({"email": "admin@ecc-sa.com.mx"},
                                            None)
        endpoint._csrf_ok = lambda handler: True
        endpoint._log = lambda user, accion: None

    def tearDown(self):
        endpoint._sesion = self._sesion
        endpoint._csrf_ok = self._csrf
        endpoint._wa = self._wa
        endpoint._log = self._log

    def test_lista_los_vinculos(self):
        endpoint._wa = lambda: WaFalso()
        codigo, datos = endpoint._listar(HandlerFalso(), {}, {})
        self.assertEqual(codigo, 200)
        self.assertEqual(datos["total"], 1)

    def test_alta_valida(self):
        falso = WaFalso()
        endpoint._wa = lambda: falso
        codigo, datos = endpoint._alta(HandlerFalso(), {}, {
            "id_cliente": "0123", "telefono": "8123211516"})
        self.assertEqual(codigo, 200)
        self.assertEqual(datos["item"]["id"], "0123")
        self.assertEqual(falso.llamadas, [("vincular", "0123",
                                           "8123211516", None)])

    def test_alta_con_telefono_en_uso_da_409(self):
        endpoint._wa = lambda: WaFalso(vinculo={
            "ok": False, "motivo": "telefono_en_uso",
            "error": "Ese teléfono ya está vinculado a otro cliente."})
        codigo, datos = endpoint._alta(HandlerFalso(), {}, {
            "id_cliente": "0123", "telefono": "8123211516"})
        self.assertEqual(codigo, 409)
        self.assertIn("otro cliente", datos["error"])

    def test_quitar_sin_csrf_no_borra(self):
        falso = WaFalso()
        endpoint._wa = lambda: falso
        endpoint._csrf_ok = lambda handler: False
        codigo, _datos = endpoint._quitar(
            HandlerFalso("/api/panel/bot/clientes/0123?telefono=8123211516"),
            {"id_cliente": "0123"}, {})
        self.assertEqual(codigo, 403)
        self.assertEqual(falso.llamadas, [])

    def test_quitar_con_csrf_borra(self):
        falso = WaFalso()
        endpoint._wa = lambda: falso
        codigo, datos = endpoint._quitar(
            HandlerFalso("/api/panel/bot/clientes/0123?telefono=8123211516"),
            {"id_cliente": "0123"}, {})
        self.assertEqual(codigo, 200)
        self.assertEqual(datos["filas"], 1)
        self.assertEqual(falso.llamadas,
                         [("desvincular", "0123", "8123211516")])


if __name__ == "__main__":
    unittest.main(verbosity=2)
