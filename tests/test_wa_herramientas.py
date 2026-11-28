"""
Pruebas de las herramientas de solo lectura de la IA (wa_herramientas.py).

Lo que se vigila:

  · que los datos propios salgan de `wa_consultas` (una sola definición);
  · que los vales ajenos y las cotizaciones pasen por `wa_politicas` ANTES de
    consultar y que sin permiso no se toque el dato del otro;
  · que un nombre desconocido o ambiguo no se adivine;
  · que la presencia cite fuente y hora, y que una base caída diga "no pude"
    en vez de "no está";
  · que el teléfono siga siendo público;
  · que `quien_lleva` lea `wa_bot_rutas` y caiga al reparto por defecto;
  · que el catálogo sea cerrado: herramienta o argumento desconocido no
    ejecuta nada y nada lanza.

La base se dobla en memoria y los colaboradores se sustituyen: no hay SQL
Server ni red.

    python -m unittest tests.test_wa_herramientas -v
"""
import os
import sys
import unittest
import unittest.mock
from datetime import datetime

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_bot  # noqa: E402
import wa_consultas  # noqa: E402
import wa_herramientas  # noqa: E402
import wa_politicas  # noqa: E402
import wa_presencia  # noqa: E402

AHORA = datetime(2026, 11, 28, 12, 0)
YO = 7
DANIEL = 1
HECTOR = 2
ROSY = 3

PERSONAL = [
    (DANIEL, "Daniel Perez", "528111111111"),
    (HECTOR, "Héctor Muñoz", "528122222222"),
    (ROSY, "Rosy Lopez", "528133333333"),
]

YO_PERSONA = {"id": YO, "nombre": "Ana Torres", "telefono": ""}


class BaseFalsa:
    """Tablas mínimas: directorio del personal y `HUB_Config`."""

    def __init__(self):
        self.personal = list(PERSONAL)
        self.rutas = None          # JSON de `wa_bot_rutas`
        self.error = None
        self.sqls = []


class CursorFalso:
    def __init__(self, base):
        self.base = base
        self.una = None
        self.todas = []

    def execute(self, sql, params=()):
        q = " ".join(str(sql).split()).upper()
        self.base.sqls.append((q, tuple(params)))
        if self.base.error:
            raise self.base.error

        if "FROM HUB_USUARIOSWHATSAPP" in q:
            self.todas = [tuple(fila) for fila in self.base.personal]
        elif "FROM HUB_CONFIG" in q:
            self.una = ((self.base.rutas,) if self.base.rutas is not None
                        else None)
        else:
            raise AssertionError(f"SQL inesperado: {q}")

    def fetchone(self):
        return self.una

    def fetchall(self):
        return self.todas

    def close(self):
        pass


class ConexionFalsa:
    def __init__(self, base):
        self.base = base

    def cursor(self, *args, **kwargs):
        return CursorFalso(self.base)


class HerramientasBase(unittest.TestCase):
    def setUp(self):
        self.base = BaseFalsa()
        self.conn = ConexionFalsa(self.base)
        self._ahora = wa_herramientas.now_mx
        wa_herramientas.now_mx = lambda: AHORA

    def tearDown(self):
        wa_herramientas.now_mx = self._ahora


# ─── Datos propios ───────────────────────────────────────────────────────────

class DatosPropios(HerramientasBase):
    def test_los_cuatro_salen_de_wa_consultas(self):
        pedidos = []

        def falso(consulta, usuario, conn=None):
            pedidos.append((consulta, usuario))
            return f"Dato de {consulta}."

        with unittest.mock.patch.object(wa_consultas, "responder", falso):
            self.assertEqual(wa_herramientas.mis_vales(YO_PERSONA,
                                                       conn=self.conn),
                             "Dato de mis vales.")
            self.assertEqual(wa_herramientas.mis_reportes(YO_PERSONA,
                                                          conn=self.conn),
                             "Dato de mis reportes.")
            self.assertEqual(wa_herramientas.mis_tickets(YO_PERSONA,
                                                         conn=self.conn),
                             "Dato de mis tickets.")
            self.assertEqual(wa_herramientas.mis_kilometros(YO_PERSONA,
                                                            conn=self.conn),
                             "Dato de mis kilometros.")

        self.assertEqual([p[0] for p in pedidos],
                         ["mis vales", "mis reportes", "mis tickets",
                          "mis kilometros"])
        self.assertTrue(all(p[1] == YO for p in pedidos))

    def test_sin_datos_responde_amable(self):
        with unittest.mock.patch.object(wa_consultas, "responder",
                                        lambda *a, **k: None):
            self.assertEqual(wa_herramientas.mis_vales(YO_PERSONA,
                                                       conn=self.conn),
                             wa_herramientas.MENSAJE_ERROR)

    def test_sin_usuario_no_toca_la_base(self):
        with unittest.mock.patch.object(wa_consultas, "responder",
                                        side_effect=AssertionError("no")):
            for persona in (None, {}, {"id": 0}, {"id": "x"}):
                self.assertEqual(
                    wa_herramientas.mis_vales(persona, conn=self.conn),
                    wa_herramientas.MENSAJE_SIN_PERSONA)


# ─── Vales de otra persona ───────────────────────────────────────────────────

class ValesDeOtro(HerramientasBase):
    def test_sin_permiso_no_consulta_al_otro(self):
        with unittest.mock.patch.object(wa_politicas, "puede_ver_vales_de",
                                        return_value=False), \
             unittest.mock.patch.object(wa_consultas, "vales_de",
                                        side_effect=AssertionError("no")):
            r = wa_herramientas.vales_de("Rosy", YO_PERSONA, conn=self.conn)
        self.assertEqual(r, wa_herramientas.MENSAJE_SIN_PERMISO)

    def test_con_permiso_redacta_en_tercera_persona(self):
        pedidos = []

        def falso(conn, usuario, nombre):
            pedidos.append((usuario, nombre))
            return "Rosy Lopez tiene 1 vale pendiente de comprobante."

        with unittest.mock.patch.object(wa_politicas, "puede_ver_vales_de",
                                        return_value=True), \
             unittest.mock.patch.object(wa_consultas, "vales_de", falso):
            r = wa_herramientas.vales_de("rosy", YO_PERSONA, conn=self.conn)

        self.assertIn("Rosy Lopez", r)
        self.assertEqual(pedidos, [(ROSY, "Rosy Lopez")])

    def test_nombre_desconocido_no_se_inventa(self):
        with unittest.mock.patch.object(wa_politicas, "puede_ver_vales_de",
                                        return_value=True), \
             unittest.mock.patch.object(wa_consultas, "vales_de",
                                        side_effect=AssertionError("no")):
            r = wa_herramientas.vales_de("Fulano", YO_PERSONA,
                                         conn=self.conn)
        self.assertEqual(r, wa_herramientas.MENSAJE_NO_LE_CONOZCO)

    def test_nombre_ambiguo_no_se_adivina(self):
        self.base.personal = [(5, "Daniel Perez", ""),
                              (6, "Daniel Ruiz", "")]
        with unittest.mock.patch.object(wa_politicas, "puede_ver_vales_de",
                                        return_value=True), \
             unittest.mock.patch.object(wa_consultas, "vales_de",
                                        side_effect=AssertionError("no")):
            r = wa_herramientas.vales_de("Daniel", YO_PERSONA,
                                         conn=self.conn)
        self.assertEqual(r, wa_herramientas.MENSAJE_NO_LE_CONOZCO)

    def test_su_propio_nombre_son_sus_vales(self):
        yo = {"id": ROSY, "nombre": "Rosy Lopez", "telefono": ""}
        with unittest.mock.patch.object(wa_politicas, "puede_ver_vales_de",
                                        return_value=True), \
             unittest.mock.patch.object(wa_consultas, "responder",
                                        lambda *a, **k: "No tienes vales pendientes."), \
             unittest.mock.patch.object(wa_consultas, "vales_de",
                                        side_effect=AssertionError("no")):
            r = wa_herramientas.vales_de("Rosy", yo, conn=self.conn)
        self.assertEqual(r, "No tienes vales pendientes.")

    def test_base_caida_no_lanza(self):
        self.base.error = RuntimeError("sin SQL Server")
        with unittest.mock.patch.object(wa_politicas, "puede_ver_vales_de",
                                        return_value=True):
            r = wa_herramientas.vales_de("Rosy", YO_PERSONA, conn=self.conn)
        self.assertEqual(r, wa_herramientas.MENSAJE_ERROR)


# ─── Presencia ───────────────────────────────────────────────────────────────

class Presencia(HerramientasBase):
    def test_cita_fuente_y_hora(self):
        datos = {"id": DANIEL, "nombre": "Daniel Perez",
                 "ultima": datetime(2026, 11, 28, 10, 15), "presente": True}
        with unittest.mock.patch.object(wa_presencia, "de_usuario",
                                        return_value=datos):
            r = wa_herramientas.presencia_de("Daniel", conn=self.conn)
        self.assertIn("hoy a las 10:15", r)
        self.assertIn("escaneo de red", r)
        self.assertIn("esta en la oficina", r)

    def test_ultima_deteccion_vieja_se_dice(self):
        datos = {"id": DANIEL, "nombre": "Daniel Perez",
                 "ultima": datetime(2026, 11, 26, 9, 5), "presente": False}
        with unittest.mock.patch.object(wa_presencia, "de_usuario",
                                        return_value=datos):
            r = wa_herramientas.presencia_de("Daniel", conn=self.conn)
        self.assertIn("26 nov 2026 a las 09:05", r)
        self.assertIn("no aparece en la red", r)

    def test_sin_registro_no_dice_que_no_esta(self):
        with unittest.mock.patch.object(wa_presencia, "de_usuario",
                                        return_value=None):
            r = wa_herramientas.presencia_de("Daniel", conn=self.conn)
        self.assertIn("No tengo registro", r)

    def test_base_caida_dice_no_pude(self):
        self.base.error = RuntimeError("sin SQL Server")
        r = wa_herramientas.presencia_de("Daniel", conn=self.conn)
        self.assertEqual(r, wa_herramientas.MENSAJE_ERROR)
        self.assertNotIn("no esta", r)

    def test_nombre_desconocido(self):
        r = wa_herramientas.presencia_de("Fulano", conn=self.conn)
        self.assertEqual(r, wa_herramientas.MENSAJE_NO_LE_CONOZCO)


# ─── Teléfonos y canalización ────────────────────────────────────────────────

class Telefonos(HerramientasBase):
    def test_telefono_es_publico(self):
        r = wa_herramientas.telefono_de("Daniel", conn=self.conn)
        self.assertIn("Daniel Perez", r)
        self.assertIn("528111111111", r)

    def test_sin_telefono_registrado(self):
        self.base.personal = [(DANIEL, "Daniel Perez", "")]
        r = wa_herramientas.telefono_de("Daniel", conn=self.conn)
        self.assertIn("No tengo el telefono", r)


class Canalizacion(HerramientasBase):
    def test_lee_wa_bot_rutas(self):
        self.base.rutas = '{"sistemas": [2], "default": [3]}'
        r = wa_herramientas.quien_lleva("sistemas", conn=self.conn)
        self.assertIn("Héctor Muñoz", r)
        self.assertIn("528122222222", r)

    def test_tema_sin_ruta_usa_default(self):
        self.base.rutas = '{"sistemas": [2], "default": [3]}'
        r = wa_herramientas.quien_lleva("ventas", conn=self.conn)
        self.assertIn("Rosy Lopez", r)

    def test_sin_config_usa_el_reparto_del_bot(self):
        self.assertIn("sistemas", wa_bot.RUTAS_DEFECTO)
        r = wa_herramientas.quien_lleva("sistemas", conn=self.conn)
        self.assertIn("Héctor Muñoz", r)

    def test_rutas_rotas_no_lanzan(self):
        self.base.rutas = "no es json"
        r = wa_herramientas.quien_lleva("sistemas", conn=self.conn)
        self.assertIn("Héctor Muñoz", r)


# ─── Cotizaciones ────────────────────────────────────────────────────────────

class Cotizaciones(HerramientasBase):
    def test_sin_permiso_no_consulta(self):
        with unittest.mock.patch.object(wa_politicas,
                                        "puede_ver_cotizaciones",
                                        return_value=False), \
             unittest.mock.patch.object(wa_consultas, "responder",
                                        side_effect=AssertionError("no")):
            self.assertEqual(
                wa_herramientas.cotizaciones_recientes(YO_PERSONA,
                                                       conn=self.conn),
                wa_herramientas.MENSAJE_SIN_PERMISO)
            self.assertEqual(
                wa_herramientas.cotizacion_por_folio("1329", YO_PERSONA,
                                                     conn=self.conn),
                wa_herramientas.MENSAJE_SIN_PERMISO)

    def test_con_permiso_usa_wa_consultas(self):
        pedidos = []
        with unittest.mock.patch.object(wa_politicas,
                                        "puede_ver_cotizaciones",
                                        return_value=True), \
             unittest.mock.patch.object(wa_consultas, "responder",
                                        lambda consulta, usuario, conn=None:
                                        pedidos.append(consulta) or "ok"):
            self.assertEqual(
                wa_herramientas.cotizaciones_recientes(YO_PERSONA,
                                                       conn=self.conn), "ok")
            self.assertEqual(
                wa_herramientas.cotizacion_por_folio("1329", YO_PERSONA,
                                                     conn=self.conn), "ok")
        self.assertEqual(pedidos, ["cotizaciones", "cotizacion 1329"])

    def test_folio_limpio_y_sin_inyeccion(self):
        pedidos = []
        with unittest.mock.patch.object(wa_politicas,
                                        "puede_ver_cotizaciones",
                                        return_value=True), \
             unittest.mock.patch.object(wa_consultas, "responder",
                                        lambda consulta, usuario, conn=None:
                                        pedidos.append(consulta) or "ok"):
            wa_herramientas.cotizacion_por_folio(" 13-29 ; drop ",
                                                 YO_PERSONA, conn=self.conn)
        self.assertEqual(pedidos, ["cotizacion 1329"])

    def test_folio_vacio(self):
        with unittest.mock.patch.object(wa_politicas,
                                        "puede_ver_cotizaciones",
                                        return_value=True):
            r = wa_herramientas.cotizacion_por_folio("", YO_PERSONA,
                                                     conn=self.conn)
        self.assertIn("folio", r)


# ─── Catálogo cerrado ────────────────────────────────────────────────────────

class Ejecutar(HerramientasBase):
    def test_catalogo_tiene_las_diez(self):
        nombres = {f["name"] for f in wa_herramientas.ESPECIFICACIONES}
        self.assertEqual(nombres, {
            "mis_vales", "mis_reportes", "mis_tickets", "mis_kilometros",
            "vales_de", "presencia_de", "telefono_de", "quien_lleva",
            "cotizaciones_recientes", "cotizacion_por_folio"})

    def test_despacha_con_los_argumentos_del_modelo(self):
        with unittest.mock.patch.object(wa_herramientas, "telefono_de",
                                        return_value="ok") as falso:
            r = wa_herramientas.ejecutar("telefono_de",
                                         {"nombre_usuario": "Daniel",
                                          "sql": "DROP TABLE x"},
                                         persona=YO_PERSONA, conn=self.conn)
        self.assertEqual(r, "ok")
        falso.assert_called_once_with("Daniel", YO_PERSONA, conn=self.conn)

    def test_herramienta_desconocida(self):
        self.assertEqual(
            wa_herramientas.ejecutar("sql_libre", {}, conn=self.conn),
            "No tengo esa herramienta.")

    def test_error_dentro_no_lanza(self):
        with unittest.mock.patch.object(wa_herramientas, "mis_vales",
                                        side_effect=RuntimeError("boom")):
            self.assertEqual(
                wa_herramientas.ejecutar("mis_vales", {},
                                         persona=YO_PERSONA, conn=self.conn),
                wa_herramientas.MENSAJE_ERROR)


if __name__ == "__main__":
    unittest.main()
