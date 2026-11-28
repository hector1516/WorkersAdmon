"""
Pruebas de las politicas de privacidad del bot de WhatsApp (wa_politicas.py).

Lo que se vigila:

  · que los admins por omision sean Oscar, Rosy, Priscila y Héctor;
  · que un ingeniero NO vea los vales de otra persona y un admin sí;
  · que las cotizaciones respeten su lista, con y sin configuración;
  · que los teléfonos del personal sigan siendo públicos para todos;
  · que una clave ausente, rota o una base caída caigan al valor por omisión.

La conexión se dobla en memoria: no se toca SQL Server.

    python -m unittest tests.test_wa_politicas -v
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_bot  # noqa: E402
import wa_politicas  # noqa: E402

OSCAR = 10
ROSY = 11
PRISCILA = 4
HECTOR = 2
INGENIERO = 7

REGISTRADO = "528111111111"
DESCONOCIDO = "528100000000"


class BaseConfig:
    def __init__(self, valores=None, error=None):
        self.valores = dict(valores or {})
        self.error = error
        self.sqls = []


class CursorConfig:
    def __init__(self, base):
        self.base = base
        self.una = None

    def execute(self, sql, params=()):
        q = " ".join(str(sql).split()).upper()
        self.base.sqls.append((q, tuple(params)))
        if self.base.error:
            raise self.base.error
        if "FROM HUB_CONFIG" not in q:
            raise AssertionError(f"SQL inesperado: {q}")
        self.una = ((self.base.valores.get(params[0]),)
                    if params[0] in self.base.valores else None)

    def fetchone(self):
        return self.una

    def fetchall(self):
        return []

    def close(self):
        pass


class ConexionConfig:
    def __init__(self, base):
        self.base = base

    def cursor(self, *args, **kwargs):
        return CursorConfig(self.base)


class Admins(unittest.TestCase):
    def setUp(self):
        self.base = BaseConfig()
        self.conn = ConexionConfig(self.base)

    def test_admins_por_omision(self):
        for admin in (OSCAR, ROSY, PRISCILA, HECTOR):
            self.assertTrue(wa_politicas.es_admin(admin, conn=self.conn), admin)
        self.assertFalse(wa_politicas.es_admin(INGENIERO, conn=self.conn))

    def test_admins_configurables(self):
        self.base.valores["wa_bot_admins"] = "[7]"
        self.assertTrue(wa_politicas.es_admin(INGENIERO, conn=self.conn))
        self.assertFalse(wa_politicas.es_admin(OSCAR, conn=self.conn))

    def test_id_falso_no_es_admin(self):
        for falso in (0, -1, None, "x"):
            self.assertFalse(wa_politicas.es_admin(falso, conn=self.conn))

    def test_config_rota_cae_al_defecto(self):
        self.base.valores["wa_bot_admins"] = "no es json"
        self.assertTrue(wa_politicas.es_admin(OSCAR, conn=self.conn))

    def test_base_caida_cae_al_defecto(self):
        self.base.error = RuntimeError("sin SQL Server")
        self.assertTrue(wa_politicas.es_admin(OSCAR, conn=self.conn))
        self.assertFalse(wa_politicas.es_admin(INGENIERO, conn=self.conn))


class ValesDeOtro(unittest.TestCase):
    def setUp(self):
        self.base = BaseConfig()
        self.conn = ConexionConfig(self.base)

    def test_ingeniero_no_ve_vales_de_otro(self):
        self.assertFalse(
            wa_politicas.puede_ver_vales_de(INGENIERO, conn=self.conn))

    def test_admins_si_ven_vales_de_otro(self):
        for admin in (OSCAR, ROSY, PRISCILA, HECTOR):
            self.assertTrue(
                wa_politicas.puede_ver_vales_de(admin, conn=self.conn), admin)

    def test_lista_propia_de_vales_ajenos(self):
        self.base.valores["wa_bot_vales_otros"] = "[7, 3]"
        self.assertTrue(
            wa_politicas.puede_ver_vales_de(INGENIERO, conn=self.conn))
        self.assertFalse(
            wa_politicas.puede_ver_vales_de(OSCAR, conn=self.conn))

    def test_sin_clave_valen_los_admins_configurados(self):
        self.base.valores["wa_bot_admins"] = "[9]"
        self.assertTrue(
            wa_politicas.puede_ver_vales_de(9, conn=self.conn))
        self.assertFalse(
            wa_politicas.puede_ver_vales_de(OSCAR, conn=self.conn))


class Cotizaciones(unittest.TestCase):
    def setUp(self):
        self.base = BaseConfig()
        self.conn = ConexionConfig(self.base)

    def test_cotizaciones_respetan_la_lista(self):
        for autorizado in (11, 4, 2, 9, 3, 10):
            self.assertTrue(
                wa_politicas.puede_ver_cotizaciones(autorizado,
                                                    conn=self.conn),
                autorizado)
        self.assertFalse(
            wa_politicas.puede_ver_cotizaciones(INGENIERO, conn=self.conn))

    def test_cotizaciones_configurables(self):
        self.base.valores["wa_bot_cotizaciones"] = "[7]"
        self.assertTrue(
            wa_politicas.puede_ver_cotizaciones(INGENIERO, conn=self.conn))
        self.assertFalse(
            wa_politicas.puede_ver_cotizaciones(ROSY, conn=self.conn))


class TelefonosPublicos(unittest.TestCase):
    """El telefono del personal no se gobierna: lo ve cualquiera que pregunte."""

    def setUp(self):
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
                {"id": 1, "nombre": "Daniel Perez", "telefono": REGISTRADO},
                {"id": 3, "nombre": "Rosy Lopez", "telefono": "528133333333"},
            ],
        }

    def test_desconocido_recibe_telefonos_del_equipo(self):
        r = wa_bot.responder("5218123211516@c.us", DESCONOCIDO,
                             "teléfonos del equipo", kb=self.kb)
        self.assertIn("Rosy Lopez", r)
        self.assertIn("528133333333", r)

    def test_registrado_recibe_telefonos_del_equipo(self):
        r = wa_bot.responder("5218123211516@c.us", REGISTRADO,
                             "teléfonos del equipo", kb=self.kb)
        self.assertIn("Rosy Lopez", r)
        self.assertIn("528133333333", r)

    def test_politicas_no_bloquean_telefonos(self):
        # No existe una funcion de permiso para telefonos: son publicos.
        self.assertFalse(hasattr(wa_politicas, "puede_ver_telefonos"))


if __name__ == "__main__":
    unittest.main()
