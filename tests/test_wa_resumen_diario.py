"""
Pruebas del resumen diario por WhatsApp (wa_resumen_diario.py).

Lo que se vigila:

  · antes de la hora configurada no sale nada;
  · sin teléfonos no manda y lo dice en el detalle (no se adivina destino);
  · se manda una sola vez al día: el segundo ciclo no repite;
  · el canal apagado no manda ni marca el día;
  · un teléfono que falla no tumba al resto; con uno bueno se marca el día;
  · el texto trae los conteos, los enlaces y ningún emoji.

La base y OpenWA se doblan en memoria; la hora se pasa a `ciclo()`.

    python -m unittest tests.test_wa_resumen_diario -v
"""
import os
import sys
import unittest
from datetime import datetime, timedelta
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_resumen_diario as rd  # noqa: E402

HOY = datetime(2026, 11, 28, 18, 35)      # sábado, después de la hora
TEMPRANO = datetime(2026, 11, 28, 10, 0)  # antes de las 18:30
AYER = HOY - timedelta(days=1)


class BaseFalsa:
    def __init__(self):
        self.config = {
            "wa_resumen_activo": "1",
            "wa_resumen_hora": "18:30",
            "wa_resumen_telefonos": "5218123211516, 5215512345678",
        }
        self.vales = []        # (Estatus, FechaSolicitud)
        self.comprobantes = set()
        self.tickets = 0
        self.reportes = 0
        self.autos = 0
        self.km = set()        # IdAutomovil con lectura esta semana
        self.tarde = 0
        self.sqls = []
        self.commits = 0
        self.cerrada = False

    def cursor(self, *a, **k):
        return CursorFalso(self)

    def commit(self):
        self.commits += 1

    def close(self):
        self.cerrada = True


class CursorFalso:
    def __init__(self, base):
        self.base = base
        self.una = None
        self.todas = []

    def execute(self, sql, params=()):
        q = " ".join(str(sql).split()).upper()
        p = tuple(params or ())
        b = self.base
        b.sqls.append((q, p))
        self.una = None
        self.todas = []

        if "MERGE HUB_CONFIG" in q:
            clave, valor = p[0], p[1]
            b.config[clave] = valor

        elif "FROM HUB_CONFIG" in q:
            self.todas = [(clave, b.config[clave]) for clave in p
                          if clave in b.config]

        elif "FROM HUB_SOLICITUDVALES" in q and "NOT EXISTS" in q:
            generados = [v for v in b.vales if v[0] == "GENERADO"]
            self.una = (len(generados),)

        elif "FROM HUB_SOLICITUDVALES" in q:
            desde, hasta = p
            deldia = [v for v in b.vales if desde <= v[1] < hasta]
            generados = sum(1 for v in deldia if v[0] == "GENERADO")
            aprobados = sum(1 for v in deldia if v[0] in ("PENDIENTE", "APROBADO"))
            self.una = (len(deldia), generados, aprobados)

        elif "FROM HUB_OXXOGASTICKETS" in q:
            self.una = (b.tickets,)

        elif "FROM REPORTESSERVICIO" in q:
            self.una = (b.reportes,)

        elif "FROM HUB_AUTOMOVILES" in q:
            self.una = (max(0, b.autos - len(b.km)),)

        elif "FROM HUB_ASISTENCIADIARIA" in q:
            self.una = (b.tarde,)

        else:
            raise AssertionError(f"SQL inesperado: {q}")

    def fetchone(self):
        return self.una

    def fetchall(self):
        return self.todas

    def close(self):
        pass


def enviar_ok(chat, texto):
    enviar_ok.llamadas.append((chat, texto))
    return True, "ok"


enviar_ok.llamadas = []


class TestVentana(unittest.TestCase):
    def setUp(self):
        enviar_ok.llamadas = []

    def test_antes_de_la_hora_no_manda(self):
        base = BaseFalsa()
        detalle, enviados = rd.ciclo(ahora=TEMPRANO, conn=base, enviar=enviar_ok)
        self.assertEqual((detalle, enviados), ("antes de la hora", 0))
        self.assertEqual(enviar_ok.llamadas, [])

    def test_sin_telefonos_no_manda_y_lo_registra(self):
        base = BaseFalsa()
        base.config["wa_resumen_telefonos"] = ""
        detalle, enviados = rd.ciclo(ahora=HOY, conn=base, enviar=enviar_ok)
        self.assertEqual(enviados, 0)
        self.assertEqual(detalle, "sin teléfonos configurados")
        self.assertEqual(enviar_ok.llamadas, [])

    def test_apagado_no_manda(self):
        base = BaseFalsa()
        base.config["wa_resumen_activo"] = "0"
        detalle, enviados = rd.ciclo(ahora=HOY, conn=base, enviar=enviar_ok)
        self.assertEqual((detalle, enviados), ("resumen apagado", 0))
        self.assertEqual(enviar_ok.llamadas, [])

    def test_canal_apagado_no_manda_ni_marca(self):
        base = BaseFalsa()
        with mock.patch("canales.activo", return_value=False):
            detalle, enviados = rd.ciclo(ahora=HOY, conn=base, enviar=enviar_ok)
        self.assertEqual((detalle, enviados), ("canal whatsapp apagado", 0))
        self.assertEqual(enviar_ok.llamadas, [])
        self.assertNotIn("wa_resumen_ultimo", base.config)


class TestEnvio(unittest.TestCase):
    def setUp(self):
        enviar_ok.llamadas = []

    def test_manda_a_todos_los_telefonos_una_vez_al_dia(self):
        base = BaseFalsa()
        detalle, enviados = rd.ciclo(ahora=HOY, conn=base, enviar=enviar_ok)
        self.assertEqual(enviados, 2)
        self.assertEqual(len(enviar_ok.llamadas), 2)
        self.assertEqual(base.config["wa_resumen_ultimo"], HOY.date().isoformat())
        self.assertIn("2 teléfonos", detalle)

        # Segundo ciclo del mismo día: no repite.
        detalle2, enviados2 = rd.ciclo(ahora=HOY, conn=base, enviar=enviar_ok)
        self.assertEqual((detalle2, enviados2), ("ya se mandó hoy", 0))
        self.assertEqual(len(enviar_ok.llamadas), 2)

    def test_si_un_telefono_falla_el_otro_sigue(self):
        base = BaseFalsa()

        def enviar(chat, texto):
            if chat.startswith("52155"):
                return False, "HTTP 500"
            return True, "ok"

        detalle, enviados = rd.ciclo(ahora=HOY, conn=base, enviar=enviar)
        self.assertEqual(enviados, 1)
        self.assertIn("1 fallo", detalle)
        self.assertEqual(base.config["wa_resumen_ultimo"], HOY.date().isoformat())

    def test_si_todos_fallan_no_marca_el_dia(self):
        base = BaseFalsa()
        detalle, enviados = rd.ciclo(
            ahora=HOY, conn=base, enviar=lambda chat, texto: (False, "caído"))
        self.assertEqual(enviados, 0)
        self.assertEqual(detalle, "no se pudo enviar a ningún teléfono")
        self.assertNotIn("wa_resumen_ultimo", base.config)


class TestTexto(unittest.TestCase):
    def setUp(self):
        enviar_ok.llamadas = []

    def test_conteos_y_enlaces(self):
        base = BaseFalsa()
        base.vales = [
            ("PENDIENTE", HOY),
            ("GENERADO", HOY),
            ("GENERADO", AYER),      # fuera del día
            ("GENERADO", AYER),
        ]
        base.tickets = 2
        base.reportes = 1
        base.autos = 3
        base.km = {1}               # dos autos sin lectura
        base.tarde = 4

        rd.ciclo(ahora=HOY, conn=base, enviar=enviar_ok)
        texto = enviar_ok.llamadas[0][1]

        self.assertIn("Resumen del 28 nov 2026", texto)
        self.assertIn("2 solicitados", texto)
        self.assertIn("1 generado", texto)
        self.assertIn("3 pendientes de comprobante", texto)
        self.assertIn("Tickets sin vale: 2", texto)
        self.assertIn("Reportes sin firmar: 1", texto)
        self.assertIn("sin registrar: 2", texto)
        self.assertIn("Llegadas tarde: 4", texto)
        self.assertIn("https://field.ecc-sa.com.mx/vales", texto)
        self.assertIn("https://field.ecc-sa.com.mx/reportes", texto)
        self.assertIn("https://field.ecc-sa.com.mx/kilometros", texto)

    def test_sin_emojis_y_corto(self):
        base = BaseFalsa()
        rd.ciclo(ahora=HOY, conn=base, enviar=enviar_ok)
        texto = enviar_ok.llamadas[0][1]
        self.assertLessEqual(len(texto), 900)
        for caracter in texto:
            self.assertFalse(0x1F300 <= ord(caracter) <= 0x1FAFF,
                             f"emoji en el resumen: {caracter!r}")
            self.assertFalse(0x2600 <= ord(caracter) <= 0x27BF,
                             f"símbolo decorativo en el resumen: {caracter!r}")


class TestConfig(unittest.TestCase):
    def test_hora_invalida_cae_a_1830(self):
        self.assertEqual(rd._hora("no es hora"), (18, 30))
        self.assertEqual(rd._hora("18"), (18, 0))
        self.assertEqual(rd._hora(" 8:05 "), (8, 5))

    def test_telefonos_invalidos_se_rechazan(self):
        cfg = {"telefonos": "5218123211516, 123, 12345"}
        destinos = rd.telefonos(cfg)
        self.assertEqual(destinos, ["5218123211516@c.us"])


if __name__ == "__main__":
    unittest.main()
