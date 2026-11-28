"""
Pruebas de la busqueda de correo del bot de WhatsApp (wa_correo.py).

Lo que se vigila:

  · que solo se vean los buzones asignados al usuario;
  · que sin `AccesoMailbox` (o inactivo) no se devuelva nada;
  · que el limite se respete y el orden sea del mas reciente al mas viejo;
  · que la ventana de 12 meses deje fuera lo viejo;
  · que un `%` escrito por el usuario no abra el buzon entero;
  · que una busqueda vacia no toque la base;
  · que un error de base devuelva lista vacia y no una excepcion;
  · que no se devuelvan adjuntos ni el cuerpo completo.

La conexion se dobla en memoria: no se toca SQL Server.

    python -m unittest tests.test_wa_correo -v
"""
import os
import sys
import unittest
from datetime import timedelta

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_correo  # noqa: E402
from tz_mx import now_mx  # noqa: E402

YO = 7
SIN_PERMISO = 8
INACTIVO = 9
OTRO = 11


class BaseFalsa:
    """Tablas minimas: usuarios, cuentas, enlaces y mensajes."""

    def __init__(self):
        self.usuarios = {YO: (1, 1), SIN_PERMISO: (1, 0), INACTIVO: (0, 1)}
        self.cuentas = {
            1: ("Ventas", "ventas@ecc-sa.com.mx"),
            2: ("Compras", "compras@ecc-sa.com.mx"),
            3: ("Direccion", "direccion@ecc-sa.com.mx"),
        }
        self.enlaces = [(YO, 1), (YO, 2), (SIN_PERMISO, 1), (INACTIVO, 1),
                        (OTRO, 3)]
        self.mensajes = []   # dicts con Id, IdCuenta, FechaCorreo, ...
        self.error = None
        self.sqls = []
        self._siguiente = 1000

    def mensaje(self, id_cuenta, asunto, extracto="", nombre="", correo="",
                dias=1, eliminado=0):
        self._siguiente += 1
        self.mensajes.append({
            "Id": self._siguiente, "IdCuenta": id_cuenta,
            "FechaCorreo": now_mx() - timedelta(days=dias),
            "RemitenteNombre": nombre, "RemitenteEmail": correo,
            "Asunto": asunto, "Extracto": extracto, "Eliminado": eliminado,
        })
        return self._siguiente


def _coincide(texto, patron):
    """LIKE simple: el patron ya viene con comodines escapados entre corchetes."""
    limpio = (patron[1:-1].replace("[[]", "[").replace("[%]", "%")
              .replace("[_]", "_"))
    return limpio.casefold() in str(texto or "").casefold()


class CursorFalso:
    def __init__(self, base):
        self.base = base
        self.todas = []

    def execute(self, sql, params=()):
        base = self.base
        q = " ".join(str(sql).split()).upper()
        base.sqls.append((q, tuple(params)))
        if base.error:
            raise base.error

        if "FROM HUB_USERS U" in q:
            activo, acceso = base.usuarios.get(params[0], (0, 0))
            filas = []
            if activo and acceso:
                for enlace_usuario, id_cuenta in base.enlaces:
                    if enlace_usuario != params[0] or id_cuenta not in base.cuentas:
                        continue
                    alias, correo = base.cuentas[id_cuenta]
                    filas.append((id_cuenta, alias, correo))
            self.todas = sorted(filas, key=lambda f: f[0])

        elif "FROM HUB_MAILBOXMENSAJES M" in q:
            limite, id_usuario, desde = params[0], params[1], params[2]
            patrones = params[3:7]
            propias = {c for u, c in base.enlaces if u == id_usuario}
            filas = [
                m for m in base.mensajes
                if m["IdCuenta"] in propias and not m["Eliminado"]
                and m["FechaCorreo"] >= desde
                and any(_coincide(m[campo], patrones[0]) for campo in
                        ("Asunto", "RemitenteNombre", "RemitenteEmail", "Extracto"))
            ]
            filas.sort(key=lambda m: (m["FechaCorreo"], m["Id"]), reverse=True)
            self.todas = [
                (m["FechaCorreo"], m["RemitenteNombre"], m["RemitenteEmail"],
                 m["Asunto"], m["Extracto"], *base.cuentas[m["IdCuenta"]])
                for m in filas[:int(limite)]
            ]

        else:
            self.todas = []

    def fetchall(self):
        return self.todas

    def fetchone(self):
        return self.todas[0] if self.todas else None

    def close(self):
        pass


class ConexionFalsa:
    def __init__(self, base):
        self.base = base

    def cursor(self):
        return CursorFalso(self.base)


class WaCorreoTest(unittest.TestCase):
    def setUp(self):
        self.base = BaseFalsa()
        self.conn = ConexionFalsa(self.base)

    def _busquedas(self):
        return [s for s, _ in self.base.sqls if "HUB_MAILBOXMENSAJES" in s]

    # ── Acceso ──────────────────────────────────────────────────────────────

    def test_01_solo_se_ven_las_cuentas_asignadas(self):
        self.base.mensaje(1, "Factura de octubre")
        self.base.mensaje(2, "Factura de compras")
        self.base.mensaje(3, "Factura de direccion")   # buzon ajeno
        resultados = wa_correo.buscar(YO, "factura", conn=self.conn)
        self.assertEqual(len(resultados), 2)
        self.assertEqual({r["cuenta"] for r in resultados}, {"Ventas", "Compras"})

    def test_02_sin_acceso_mailbox_no_devuelve_nada(self):
        self.base.mensaje(1, "Factura de octubre")
        self.assertEqual(wa_correo.buscar(SIN_PERMISO, "factura", conn=self.conn), [])
        # Ni siquiera se consulta la tabla de correo.
        self.assertEqual(self._busquedas(), [])

    def test_03_usuario_inactivo_tampoco(self):
        self.base.mensaje(1, "Factura de octubre")
        self.assertEqual(wa_correo.buscar(INACTIVO, "factura", conn=self.conn), [])

    def test_04_usuario_inexistente_o_falso_no_toca_la_base(self):
        self.assertEqual(wa_correo.buscar(None, "factura", conn=self.conn), [])
        self.assertEqual(wa_correo.buscar("telefono", "factura", conn=self.conn), [])
        self.assertEqual(wa_correo.buscar(0, "factura", conn=self.conn), [])
        self.assertEqual(self.base.sqls, [])

    def test_05_cuentas_visibles(self):
        self.assertEqual(wa_correo.cuentas_visibles(YO, conn=self.conn),
                         ["Ventas", "Compras"])
        self.assertEqual(wa_correo.cuentas_visibles(SIN_PERMISO, conn=self.conn), [])

    def test_06_puede_ver_cuenta_por_alias_o_correo(self):
        self.assertTrue(wa_correo.puede_ver_cuenta(YO, "Ventas", conn=self.conn))
        self.assertTrue(wa_correo.puede_ver_cuenta(
            YO, "compras@ecc-sa.com.mx", conn=self.conn))
        self.assertFalse(wa_correo.puede_ver_cuenta(YO, "Direccion", conn=self.conn))
        self.assertFalse(wa_correo.puede_ver_cuenta(SIN_PERMISO, "Ventas", conn=self.conn))
        self.assertFalse(wa_correo.puede_ver_cuenta(YO, "", conn=self.conn))

    # ── Resultados ──────────────────────────────────────────────────────────

    def test_07_limite_respetado_y_mas_recientes_primero(self):
        for dias in range(1, 11):
            self.base.mensaje(1, f"Factura numero {dias}", dias=dias)
        resultados = wa_correo.buscar(YO, "factura", limite=3, conn=self.conn)
        self.assertEqual(len(resultados), 3)
        self.assertEqual([r["asunto"] for r in resultados],
                         ["Factura numero 1", "Factura numero 2", "Factura numero 3"])

    def test_08_limite_fuera_de_rango_se_acota(self):
        for dias in range(1, 31):
            self.base.mensaje(1, f"Factura numero {dias}", dias=dias)
        self.assertEqual(len(wa_correo.buscar(YO, "factura", limite=0,
                                              conn=self.conn)), 1)
        self.assertEqual(len(wa_correo.buscar(YO, "factura", limite=999,
                                              conn=self.conn)), wa_correo.LIMITE_MAX)

    def test_09_ventana_de_doce_meses(self):
        self.base.mensaje(1, "Factura reciente", dias=30)
        self.base.mensaje(1, "Factura vieja", dias=400)
        resultados = wa_correo.buscar(YO, "factura", conn=self.conn)
        self.assertEqual([r["asunto"] for r in resultados], ["Factura reciente"])

    def test_10_eliminados_no_salen(self):
        self.base.mensaje(1, "Factura viva")
        self.base.mensaje(1, "Factura borrada", eliminado=1)
        resultados = wa_correo.buscar(YO, "factura", conn=self.conn)
        self.assertEqual([r["asunto"] for r in resultados], ["Factura viva"])

    def test_11_forma_del_resultado_sin_adjuntos_ni_cuerpo(self):
        self.base.mensaje(1, "Factura de octubre", extracto="Adjunto la factura " * 30,
                          nombre="Proveedor SA", correo="proveedor@example.com")
        resultado = wa_correo.buscar(YO, "factura", conn=self.conn)[0]
        self.assertEqual(set(resultado), {"fecha", "de", "asunto", "cuenta", "fragmento"})
        self.assertEqual(resultado["de"], "Proveedor SA")
        self.assertEqual(resultado["cuenta"], "Ventas")
        self.assertLessEqual(len(resultado["fragmento"]), wa_correo.LARGO_FRAGMENTO)
        self.assertIn("2026", resultado["fecha"])

    def test_12_busqueda_vacia_no_toca_la_base(self):
        self.base.mensaje(1, "Factura de octubre")
        self.assertEqual(wa_correo.buscar(YO, "", conn=self.conn), [])
        self.assertEqual(wa_correo.buscar(YO, "   ", conn=self.conn), [])
        self.assertEqual(self.base.sqls, [])

    def test_13_comodin_porcentaje_no_abre_el_buzon(self):
        self.base.mensaje(1, "Factura de octubre")
        self.base.mensaje(2, "Aviso de compras")
        self.assertEqual(wa_correo.buscar(YO, "%", conn=self.conn), [])
        self.assertEqual(wa_correo.buscar(YO, "_", conn=self.conn), [])

    def test_14_busca_en_remitente_y_extracto(self):
        self.base.mensaje(1, "Sin coincidencia", nombre="Juan Perez")
        self.base.mensaje(1, "Otra cosa", extracto="te envio la cotizacion")
        self.assertEqual(len(wa_correo.buscar(YO, "perez", conn=self.conn)), 1)
        self.assertEqual(len(wa_correo.buscar(YO, "cotizacion", conn=self.conn)), 1)

    # ── Errores ─────────────────────────────────────────────────────────────

    def test_15_error_de_base_no_rompe(self):
        self.base.error = RuntimeError("SQL Server caido")
        self.assertEqual(wa_correo.buscar(YO, "factura", conn=self.conn), [])
        self.assertEqual(wa_correo.cuentas_visibles(YO, conn=self.conn), [])
        self.assertFalse(wa_correo.puede_ver_cuenta(YO, "Ventas", conn=self.conn))


if __name__ == "__main__":
    unittest.main()
