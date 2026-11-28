"""
Pruebas de la vida privada fuera de las respuestas (wa_privacidad.py).

Lo que se vigila:

  · que la pregunta de Daniel sobre Víctor se detecte, y que "mi sueldo" o
    "salario mínimo" no se confundan con una pregunta sobre un tercero;
  · que la primera respuesta no se burle de la persona ni confirme nada;
  · que la segunda sea más seca que la primera;
  · que la tercera ya canalice con una persona y su teléfono;
  · que a un desconocido se le conteste formal, sin nombre y sin chiste;
  · que el bot no pase por `wa_persona.sarcasmo` ni por `wa_redaccion`;
  · que la insistencia del día se cuente en `HUB_WaRecordatorios`.

La conexión se dobla en memoria: no se toca SQL Server.

    python -m unittest tests.test_wa_privacidad -v
"""
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_bot  # noqa: E402
import wa_persona  # noqa: E402
import wa_privacidad  # noqa: E402
import wa_redaccion  # noqa: E402

CHAT = "5218123211516@c.us"
REGISTRADO = "528111111111"          # Daniel Perez
DESCONOCIDO = "528100000000"

PREGUNTA = "Porque el compañero victor es gay"


def kb_falso():
    return {
        "empresa_telefono": "8181234567",
        "empresa_whatsapp": "528181234567",
        "direccion": "Av. Constitucion 123, Monterrey, NL",
        "horario_texto": wa_bot.HORARIO_TEXTO,
        "horario_lv": "09:00 a 18:30",
        "horario_sab": "09:30 a 13:30",
        "rutas": {"ventas": [1, 2], "facturas": [3], "default": [4]},
        "servicios": ["Mantenimiento industrial"],
        "personal": [
            {"id": 1, "nombre": "Daniel Perez", "telefono": REGISTRADO},
            {"id": 2, "nombre": "Alejandro Ruiz", "telefono": "528122222222"},
            {"id": 3, "nombre": "Rosy Lopez", "telefono": "528133333333"},
            {"id": 4, "nombre": "Priscila Gomez", "telefono": "528144444444"},
            {"id": 5, "nombre": "Héctor Salas", "telefono": "528155555555"},
            {"id": 6, "nombre": "Víctor Nava", "telefono": "528166666666"},
        ],
        "ia": "0",
        "sarcasmo": "1",
    }


class BaseRecordatorios:
    """Doble de `HUB_WaRecordatorios`: un conteo por (tipo, clave, id, día)."""

    def __init__(self):
        self.filas = {}
        self.sqls = []
        self.commits = 0


class CursorRecordatorios:
    def __init__(self, base):
        self.base = base
        self.una = None

    def execute(self, sql, params=()):
        q = " ".join(str(sql).split()).upper()
        self.base.sqls.append((q, tuple(params)))
        tipo, clave, usuario, dia = params[0], params[1], int(params[2]), params[3]
        llave = (tipo, clave, usuario, dia)
        if q.startswith("MERGE HUB_WARECORDATORIOS"):
            self.base.filas[llave] = self.base.filas.get(llave, 0) + 1
            self.una = None
        elif q.startswith("SELECT DETALLE FROM HUB_WARECORDATORIOS"):
            valor = self.base.filas.get(llave)
            self.una = (str(valor),) if valor is not None else None
        else:
            raise AssertionError(f"SQL inesperado: {q}")

    def fetchone(self):
        return self.una

    def fetchall(self):
        return []

    def close(self):
        pass


class ConexionRecordatorios:
    def __init__(self, base):
        self.base = base

    def cursor(self, *args, **kwargs):
        return CursorRecordatorios(self.base)

    def commit(self):
        self.base.commits += 1

    def rollback(self):
        pass


class Deteccion(unittest.TestCase):
    def test_detecta_la_pregunta_por_victor(self):
        self.assertTrue(wa_privacidad.es_privado(wa_bot._normalizar(PREGUNTA)))
        for texto in ("¿Víctor es católico?", "cuánto gana el compañero",
                      "ya tiene novia Alejandro", "votó por el panista",
                      "está enfermo Héctor", "se ve gordo", "su apariencia"):
            self.assertTrue(wa_privacidad.es_privado(wa_bot._normalizar(texto)),
                            texto)

    def test_mi_sueldo_y_salario_minimo_no_son_vida_ajena(self):
        for texto in ("necesito mi sueldo", "cuánto es el salario mínimo",
                      "mi recibo de nómina", "no recibo respuesta de RH",
                      "cuándo sube el salario mínimo"):
            self.assertFalse(wa_privacidad.es_privado(wa_bot._normalizar(texto)),
                             texto)

    def test_palabra_completa(self):
        # "feo" dentro de "feo" sí; dentro de otra palabra no.
        self.assertFalse(wa_privacidad.es_privado("un feodal"))
        self.assertFalse(wa_privacidad.es_privado(""))


class Respuestas(unittest.TestCase):
    def test_primera_no_se_burla_de_la_persona(self):
        r = wa_privacidad.respuesta("Daniel", wa_bot._normalizar(PREGUNTA),
                                    persona="Víctor")
        self.assertIn("Daniel, eso no lo sé", r)
        self.assertIn("pregúntale a Víctor en persona", r)
        self.assertNotIn("gay", r.lower())
        self.assertEqual([c for c in wa_bot.CHISTES if c in r], [])
        self.assertNotIn("jaja", r.lower())
        self.assertNotIn("😀", r)

    def test_segunda_es_mas_seca(self):
        primera = wa_privacidad.respuesta("Daniel", PREGUNTA, 0,
                                          persona="Víctor")
        segunda = wa_privacidad.respuesta("Daniel", PREGUNTA, 1)
        self.assertIn("Va en serio", segunda)
        self.assertLess(len(segunda), len(primera))
        self.assertNotIn("Víctor", segunda)

    def test_tercera_canaliza_con_telefono(self):
        r = wa_privacidad.respuesta("Daniel", PREGUNTA, 2,
                                    responsables="Priscila (528144444444)")
        self.assertIn("quedó registrado", r)
        self.assertIn("Priscila", r)
        self.assertIn("528144444444", r)

    def test_desconocido_formal_sin_nombre(self):
        self.assertEqual(wa_privacidad.respuesta("", PREGUNTA),
                         "Esa información no la puedo compartir.")
        self.assertEqual(wa_privacidad.respuesta("", PREGUNTA, 2),
                         "Esa información no la puedo compartir.")


class Insistencia(unittest.TestCase):
    def test_cuenta_los_avisos_del_dia(self):
        base = BaseRecordatorios()
        conn = ConexionRecordatorios(base)
        self.assertEqual(wa_privacidad.insistio(1, conn=conn), 0)
        self.assertEqual(wa_privacidad.registrar(1, conn=conn), 1)
        self.assertEqual(wa_privacidad.registrar(1, conn=conn), 2)
        self.assertEqual(wa_privacidad.insistio(1, conn=conn), 2)
        # Otro usuario lleva su propia cuenta.
        self.assertEqual(wa_privacidad.insistio(2, conn=conn), 0)
        # No gasta el tope diario de recordatorios: no es un aviso enviado.
        merge = [q for q, _ in base.sqls if q.startswith("MERGE")][0]
        self.assertIn("GETDATE(), 0, '1'", merge)

    def test_id_invalido_no_toca_la_base(self):
        base = BaseRecordatorios()
        conn = ConexionRecordatorios(base)
        self.assertEqual(wa_privacidad.registrar("telefono", conn=conn), 0)
        self.assertEqual(wa_privacidad.insistio(None, conn=conn), 0)
        self.assertEqual(base.sqls, [])


class EnElBot(unittest.TestCase):
    def setUp(self):
        self.kb = kb_falso()

    def test_la_pregunta_no_pasa_por_sarcasmo_ni_redaccion(self):
        original_sarcasmo = wa_persona.sarcasmo
        original_mejorar = wa_redaccion.mejorar

        def prohibido(*args, **kwargs):
            raise AssertionError("no debe llamarse en vida privada")

        wa_persona.sarcasmo = prohibido
        wa_redaccion.mejorar = prohibido
        try:
            r = wa_bot.responder(CHAT, REGISTRADO, PREGUNTA, kb=self.kb)
        finally:
            wa_persona.sarcasmo = original_sarcasmo
            wa_redaccion.mejorar = original_mejorar

        self.assertIsNotNone(r)
        self.assertIn("Daniel, eso no lo sé", r)
        self.assertIn("Víctor", r)
        self.assertNotIn("no entendí", r.lower())

    def test_desconocido_recibe_la_formal(self):
        r = wa_bot.responder(CHAT, DESCONOCIDO, PREGUNTA, kb=self.kb)
        self.assertEqual(r, "Esa información no la puedo compartir.")

    def test_registra_y_cuenta_la_insistencia(self):
        base = BaseRecordatorios()
        conn = ConexionRecordatorios(base)
        primera = wa_bot.responder(CHAT, REGISTRADO, PREGUNTA, kb=self.kb,
                                   conn=conn)
        segunda = wa_bot.responder(CHAT, REGISTRADO, PREGUNTA, kb=self.kb,
                                   conn=conn)
        tercera = wa_bot.responder(CHAT, REGISTRADO, PREGUNTA, kb=self.kb,
                                   conn=conn)
        self.assertIn("eso no lo sé", primera)
        self.assertIn("Va en serio", segunda)
        self.assertIn("quedó registrado", tercera)

    def test_sin_base_no_cuenta_y_contesta_formal(self):
        # Sin base no hay personal que reconocer: se contesta como desconocido.
        import eccsa_db
        original = eccsa_db.get_connection
        wa_bot._kb_cache_reset()
        try:
            eccsa_db.get_connection = lambda: (_ for _ in ()).throw(
                RuntimeError("sin SQL Server"))
            r = wa_bot.responder(CHAT, REGISTRADO, PREGUNTA)
        finally:
            eccsa_db.get_connection = original
            wa_bot._kb_cache_reset()
        self.assertEqual(r, "Esa información no la puedo compartir.")


if __name__ == "__main__":
    unittest.main()
