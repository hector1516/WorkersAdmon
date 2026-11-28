"""
Pruebas de la presencia por red del bot de WhatsApp (wa_presencia.py).

Lo que se vigila:

  · que un escaneo reciente cuente como presente y uno viejo no;
  · que la ventana de minutos sea configurable (`wa_presencia_min`);
  · que `de_usuario` devuelva la ULTIMA deteccion aunque sea vieja;
  · que alguien sin dispositivo activo devuelva None (nunca se inventa);
  · que el bot cite la fuente y la hora, y aclare la limitacion del WiFi.

La conexión se dobla en memoria: no se toca SQL Server.

    python -m unittest tests.test_wa_presencia -v
"""
import os
import sys
import unittest
from datetime import datetime

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_bot  # noqa: E402
import wa_presencia  # noqa: E402

AHORA = datetime(2026, 11, 23, 10, 42)

HECTOR_ID = 5
DANIEL_ID = 7
SIN_DISPOSITIVO = 9

REGISTRADO = "528111111111"


def hace(minutos):
    from datetime import timedelta
    return AHORA - timedelta(minutes=minutos)


class BaseRed:
    def __init__(self):
        self.usuarios = {HECTOR_ID: "Héctor Salas", DANIEL_ID: "Daniel Perez",
                         SIN_DISPOSITIVO: "Sin Dispositivo"}
        self.dispositivos = [
            # (Id, MACAddress, IdUsuario, Activo)
            (1, "AA:BB:CC:DD:EE:05", HECTOR_ID, 1),
            (2, " aa:bb:cc:dd:ee:07 ", DANIEL_ID, 1),
            (3, "AA:BB:CC:DD:EE:09", SIN_DISPOSITIVO, 0),
        ]
        self.escaneos = []       # (MACAddress, FechaScan)
        self.config = {}
        self.error = None


def _mac(valor):
    return " ".join(str(valor or "").upper().split()).replace(" ", "")


class CursorRed:
    def __init__(self, base):
        self.base = base
        self.una = None
        self.todas = []

    def execute(self, sql, params=()):
        base = self.base
        q = " ".join(str(sql).split()).upper()
        if base.error:
            raise base.error

        if "FROM HUB_CONFIG" in q:
            clave = params[0] if params else ""
            valor = base.config.get(clave)
            self.una = (valor,) if valor is not None else None
            return

        activos = {_mac(mac): uid
                   for _, mac, uid, activo in base.dispositivos if activo}

        if "GROUP BY U.ID" in q:
            desde = params[0]
            ultimas = {}
            for mac, fecha in base.escaneos:
                uid = activos.get(_mac(mac))
                if uid is None or fecha < desde:
                    continue
                if uid not in ultimas or fecha > ultimas[uid]:
                    ultimas[uid] = fecha
            filas = [(uid, base.usuarios.get(uid, ""), fecha)
                     for uid, fecha in ultimas.items()]
            filas.sort(key=lambda f: f[2], reverse=True)
            self.todas = filas
            return

        if "WHERE U.ID = %S" in q:
            uid = params[0]
            fechas = [fecha for mac, fecha in base.escaneos
                      if activos.get(_mac(mac)) == uid]
            if fechas:
                fila = (uid, base.usuarios.get(uid, ""), max(fechas))
                self.una = fila
                # `wa_presencia` lee con fetchall (TOP 1).
                self.todas = [fila]
            return

        self.una, self.todas = None, []

    def fetchone(self):
        return self.una

    def fetchall(self):
        return self.todas

    def close(self):
        pass


class ConexionRed:
    def __init__(self, base):
        self.base = base

    def cursor(self, *args, **kwargs):
        return CursorRed(self.base)


class Presencia(unittest.TestCase):
    def setUp(self):
        self.base = BaseRed()
        self.conn = ConexionRed(self.base)
        self._ahora = wa_presencia.now_mx
        wa_presencia.now_mx = lambda: AHORA

    def tearDown(self):
        wa_presencia.now_mx = self._ahora

    def test_presencia_reciente(self):
        self.base.escaneos = [
            ("AA:BB:CC:DD:EE:05", hace(3)),
            ("AA:BB:CC:DD:EE:07", hace(40)),
        ]
        lista = wa_presencia.presentes(conn=self.conn)
        self.assertEqual([p["id"] for p in lista], [HECTOR_ID])
        self.assertEqual(lista[0]["nombre"], "Héctor Salas")
        self.assertEqual(lista[0]["ultima"], hace(3))

    def test_la_mac_se_compara_normalizada(self):
        self.base.escaneos = [("aa:bb:cc:dd:ee:07", hace(2))]
        lista = wa_presencia.presentes(conn=self.conn)
        self.assertEqual([p["id"] for p in lista], [DANIEL_ID])

    def test_presencia_vieja_no_cuenta(self):
        self.base.escaneos = [("AA:BB:CC:DD:EE:07", hace(40))]
        self.assertEqual(wa_presencia.presentes(conn=self.conn), [])

    def test_de_usuario_devuelve_la_ultima_deteccion_vieja(self):
        self.base.escaneos = [
            ("AA:BB:CC:DD:EE:07", hace(90)),
            ("AA:BB:CC:DD:EE:07", hace(40)),
        ]
        datos = wa_presencia.de_usuario(DANIEL_ID, conn=self.conn)
        self.assertEqual(datos["id"], DANIEL_ID)
        self.assertEqual(datos["ultima"], hace(40))
        self.assertFalse(datos["presente"])

    def test_de_usuario_presente(self):
        self.base.escaneos = [("AA:BB:CC:DD:EE:07", hace(2))]
        datos = wa_presencia.de_usuario(DANIEL_ID, conn=self.conn)
        self.assertTrue(datos["presente"])

    def test_sin_dispositivo_devuelve_none(self):
        self.base.escaneos = [("AA:BB:CC:DD:EE:09", hace(2))]
        self.assertIsNone(
            wa_presencia.de_usuario(SIN_DISPOSITIVO, conn=self.conn))
        self.assertIsNone(wa_presencia.de_usuario(404, conn=self.conn))

    def test_minutos_configurables(self):
        self.base.escaneos = [("AA:BB:CC:DD:EE:07", hace(40))]
        self.assertEqual(
            wa_presencia.presentes(conn=self.conn, minutos=60),
            [{"id": DANIEL_ID, "nombre": "Daniel Perez",
              "ultima": hace(40)}])
        self.assertEqual(wa_presencia.presentes(conn=self.conn, minutos=5), [])

    def test_ventana_desde_la_configuracion(self):
        self.base.config["wa_presencia_min"] = "60"
        self.assertEqual(wa_presencia.minutos_ventana(self.conn), 60)
        self.base.escaneos = [("AA:BB:CC:DD:EE:07", hace(40))]
        # `minutos=None` es lo que usa el bot: lee la clave de HUB_Config.
        self.assertEqual(
            len(wa_presencia.presentes(conn=self.conn, minutos=None)), 1)

    def test_error_de_base_no_se_disfraza_de_ausencia(self):
        self.base.error = RuntimeError("sin SQL Server")
        with self.assertRaises(RuntimeError):
            wa_presencia.presentes(conn=self.conn)
        with self.assertRaises(RuntimeError):
            wa_presencia.de_usuario(DANIEL_ID, conn=self.conn)


class PresenciaEnBot(unittest.TestCase):
    """El bot cita la fuente y la hora, y aclara que es el WiFi."""

    def setUp(self):
        self.base = BaseRed()
        self.conn = ConexionRed(self.base)
        self._ahora = wa_presencia.now_mx
        wa_presencia.now_mx = lambda: AHORA
        self.kb = {
            "empresa_telefono": "8181234567",
            "empresa_whatsapp": "",
            "direccion": "",
            "horario_texto": wa_bot.HORARIO_TEXTO,
            "horario_lv": "09:00 a 18:30",
            "horario_sab": "09:30 a 13:30",
            "rutas": {},
            "servicios": [],
            "personal": [
                {"id": HECTOR_ID, "nombre": "Héctor Salas",
                 "telefono": REGISTRADO},
            ],
        }

    def tearDown(self):
        wa_presencia.now_mx = self._ahora

    def responder(self, texto):
        return wa_bot.responder("5218123211516@c.us", REGISTRADO, texto,
                                kb=self.kb, ahora=AHORA, conn=self.conn)

    def test_quien_esta_cita_modulo_y_hora(self):
        self.base.escaneos = [("AA:BB:CC:DD:EE:05", hace(3))]
        r = self.responder("¿quién está?")
        self.assertIn("módulo de asistencia por red", r)
        self.assertIn("10:39", r)
        self.assertIn("Héctor Salas", r)
        self.assertIn("WiFi de la oficina", r)

    def test_esta_hector_responde_ultima_deteccion(self):
        self.base.escaneos = [("AA:BB:CC:DD:EE:05", hace(90))]
        r = self.responder("¿está Héctor?")
        self.assertIn("módulo de asistencia por red", r)
        self.assertIn("última vez a las 09:12", r)
        self.assertIn("no ha aparecido", r)
        self.assertIn("WiFi de la oficina", r)


if __name__ == "__main__":
    unittest.main()
