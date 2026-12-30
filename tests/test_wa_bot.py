"""
Pruebas del motor de respuestas del bot publico de WhatsApp (wa_bot.py).

Lo que se vigila:

  · que el desconocido reciba un saludo formal y SIN chiste;
  · que al registrado se le llame por su nombre, se le diga que puede hacer y
    se le agregue UN chiste;
  · que la urgencia y factura/cobranza apaguen el humor;
  · que un insulto al bot reciba reconocimiento seco y un hecho real propio,
    y que urgencia, factura, ausencias y desconocidos queden neutros;
  · que abierto/cerrado dependa de la hora inyectada (sin depender del reloj);
  · que direccion + mapa, telefonos del equipo y canalizacion salgan con el
    responsable correcto;
  · que precios y datos de clientes se rechacen y se canalicen;
  · que lo vacio, los emojis sueltos y los grupos no se contesten.

La base se dobla en memoria: no se toca SQL Server.

    python -m unittest tests.test_wa_bot -v
"""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from urllib.parse import quote

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_bot  # noqa: E402
import wa_consultas  # noqa: E402
import wa_menu  # noqa: E402
import wa_pendientes  # noqa: E402
import wa_persona  # noqa: E402
import wa_politicas  # noqa: E402
import wa_presencia  # noqa: E402
import wa_vales_solicitud  # noqa: E402
import eccsa_db  # noqa: E402

CHAT = "5218123211516@c.us"
DESCONOCIDO = "528100000000"
REGISTRADO = "528111111111"          # Daniel Perez
DIRECCION = "Av. Constitucion 123, Monterrey, NL"

# Lunes 23-nov-2026 10:00, sabado 21-nov-2026 10:00, domingo 22-nov-2026 12:00.
LUNES_10 = datetime(2026, 11, 23, 10, 0)
LUNES_19 = datetime(2026, 11, 23, 19, 0)
SABADO_10 = datetime(2026, 11, 21, 10, 0)
SABADO_14 = datetime(2026, 11, 21, 14, 0)
DOMINGO_12 = datetime(2026, 11, 22, 12, 0)


def kb_falso(**extra):
    kb = {
        "empresa_telefono": "8181234567",
        "empresa_whatsapp": "528181234567",
        "direccion": DIRECCION,
        "horario_texto": wa_bot.HORARIO_TEXTO,
        "horario_lv": "09:00 a 18:30",
        "horario_sab": "09:30 a 13:30",
        # ventas -> Daniel y Alejandro; facturas -> Rosy; default -> Priscila.
        "rutas": {"ventas": [1, 2], "facturas": [3], "default": [4]},
        "servicios": ["Mantenimiento industrial",
                      "Proyectos de automatizacion"],
        "personal": [
            {"id": 1, "nombre": "Daniel Perez", "telefono": REGISTRADO},
            {"id": 2, "nombre": "Alejandro Ruiz", "telefono": "528122222222"},
            {"id": 3, "nombre": "Rosy Lopez", "telefono": "528133333333"},
            {"id": 4, "nombre": "Priscila Gomez", "telefono": "528144444444"},
            {"id": 5, "nombre": "Héctor Salas", "telefono": "528155555555"},
        ],
    }
    kb.update(extra)
    return kb


def chistes_en(texto):
    return [chiste for chiste in wa_bot.CHISTES if chiste in (texto or "")]


class BotWa(unittest.TestCase):
    def setUp(self):
        self.kb = kb_falso()
        # El humor es ocasional (50%); en las pruebas se fuerza para que el
        # resultado no dependa del azar.
        self._azar = wa_bot.random.random
        wa_bot.random.random = lambda: 0.0
        wa_menu.limpiar()

    def tearDown(self):
        wa_menu.limpiar()
        wa_bot.random.random = self._azar

    def responder(self, texto, telefono=DESCONOCIDO, ahora=None, kb=None,
                  conn=None):
        return wa_bot.responder(CHAT, telefono, texto,
                                kb=self.kb if kb is None else kb, ahora=ahora,
                                conn=conn)

    # ── desconocido ──────────────────────────────────────────────────────────
    def test_lectura_con_vehiculo_en_una_frase(self):
        self.assertEqual(
            wa_bot._lectura_con_vehiculo("Odometero versa acero 153738 km"),
            (153738, "versa acero"))
        self.assertEqual(
            wa_bot._lectura_con_vehiculo("153,738 km del versa acero"),
            (153738, "versa acero"))

    def test_pregunta_de_kilometros_no_se_guarda(self):
        lectura, vehiculo = wa_bot._lectura_con_vehiculo(
            "¿cuántos km tiene el versa acero?")
        self.assertIsNone(lectura)
        self.assertEqual(vehiculo, "")

    def test_cortesia_sola_no_consume_ia(self):
        r = self.responder("muchas gracias")
        self.assertIn("Con gusto", r)
        self.assertNotIn("No entendí", r)

    def test_cortesia_con_pregunta_no_se_confunde(self):
        r = self.responder("gracias, ¿a qué hora abren?")
        self.assertIn("9:00", r)

    def test_desconocido_saluda_formal_sin_chiste(self):
        r = self.responder("hola")
        self.assertIsNotNone(r)
        self.assertIn("Volt, el asistente de ECCSA", r)
        self.assertIn("horario", r.lower())
        self.assertIn("dirección", r.lower())
        self.assertIn("teléfonos", r.lower())
        self.assertEqual(chistes_en(r), [])

    def test_desconocido_no_recibe_humor_ni_preguntando_datos(self):
        r = self.responder("hola, ¿me ayudas con los servicios?")
        self.assertEqual(chistes_en(r), [])

    # ── registrado ───────────────────────────────────────────────────────────
    def test_menu_completo_solo_para_registrados(self):
        r = self.responder("menú", telefono=REGISTRADO)
        self.assertIn("1. Pedir vale", r)
        self.assertIn("3. Mis reportes", r)
        self.assertIn("8. Oficina", r)

    def test_numero_tarde_avisa_que_el_menu_caduco(self):
        original = wa_menu.VIGENCIA_SEG
        wa_menu.VIGENCIA_SEG = -1
        try:
            self.responder("menú", telefono=REGISTRADO)
            r = self.responder("1", telefono=REGISTRADO)
        finally:
            wa_menu.VIGENCIA_SEG = original
        self.assertIn("memoria", r.lower())
        self.assertIn("menú", r.lower())

    def test_numero_del_menu_interno_muestra_la_seccion(self):
        self.responder("menú", telefono=REGISTRADO)
        r = self.responder("5", telefono=REGISTRADO)
        self.assertIn("Remisiones", r)
        self.assertIn("nueva remisión", r)

    def test_opcion_9_usa_el_flujo_nuevo_de_galeria(self):
        self.responder("menú", telefono=REGISTRADO)
        r = self.responder("9", telefono=REGISTRADO)
        self.assertIn("menu fotos", r.lower())
        self.assertIn("subir", r.lower())
        self.assertNotIn("envía \"subir\" o \"10\"", r)

    def test_numero_del_menu_publico_contesta_horario(self):
        self.responder("menú")
        r = self.responder("1")
        self.assertIn("9:00", r)

    def test_numero_sin_menu_no_abre_el_menu(self):
        r = self.responder("179679")
        self.assertNotIn("1. Pedir vale", r)

    def test_menu_de_desconocido_es_el_publico(self):
        r = self.responder("menú")
        self.assertNotIn("solicitar vale", r)
        self.assertIn("Horario", r)

    def test_registrado_nombre_capacidades_y_un_chiste(self):
        r = self.responder("hola", telefono=REGISTRADO)
        self.assertIn("Daniel", r)
        bajo = r.lower()
        for capacidad in ("horario", "dirección", "teléfonos", "canaliz"):
            self.assertIn(capacidad, bajo)
        self.assertIn("tickets", bajo)
        self.assertEqual(len(chistes_en(r)), 1)

    def test_humor_varia_entre_mensajes_seguidos(self):
        primero = self.responder("hola", telefono=REGISTRADO)
        segundo = self.responder("hola", telefono=REGISTRADO)
        chiste1 = chistes_en(primero)
        chiste2 = chistes_en(segundo)
        self.assertEqual(len(chiste1), 1)
        self.assertEqual(len(chiste2), 1)
        self.assertNotEqual(chiste1[0], chiste2[0])

    def test_urgencia_apaga_el_humor(self):
        r = self.responder("urgente, no funciona el sistema",
                           telefono=REGISTRADO)
        self.assertIsNotNone(r)
        self.assertEqual(chistes_en(r), [])
        self.assertIn("Héctor", r)

    def test_factura_apaga_el_humor_y_canaliza_a_rosy(self):
        r = self.responder("necesito una factura", telefono=REGISTRADO)
        self.assertEqual(chistes_en(r), [])
        self.assertIn("Rosy", r)

    # ── horario ──────────────────────────────────────────────────────────────
    def test_horario_abierto_lunes(self):
        r = self.responder("¿están abiertos?", ahora=LUNES_10)
        self.assertIn("abierto", r.lower())
        self.assertIn("18:30", r)

    def test_horario_cerrado_lunes_de_noche(self):
        r = self.responder("¿a qué hora abren?", ahora=LUNES_19)
        self.assertIn("cerrado", r.lower())

    def test_horario_sabado_en_la_manana_abierto(self):
        r = self.responder("horario", ahora=SABADO_10)
        self.assertIn("abierto", r.lower())
        self.assertIn("13:30", r)

    def test_horario_sabado_tarde_cerrado(self):
        r = self.responder("horario", ahora=SABADO_14)
        self.assertIn("cerrado", r.lower())

    def test_horario_domingo_cerrado(self):
        r = self.responder("¿están abiertos?", ahora=DOMINGO_12)
        self.assertIn("cerrado", r.lower())

    # ── datos publicos ───────────────────────────────────────────────────────
    def test_direccion_y_enlace_de_mapa(self):
        r = self.responder("¿dónde están?")
        self.assertIn(DIRECCION, r)
        self.assertIn("https://maps.google.com/?q=", r)
        self.assertIn(quote(DIRECCION, safe=""), r)

    def test_sin_direccion_no_inventa_y_manda_al_telefono(self):
        kb = kb_falso(direccion="")
        r = self.responder("¿dónde están?", kb=kb)
        self.assertIn("No tengo cargada la dirección exacta", r)
        self.assertIn("8181234567", r)

    def test_telefono_de_alguien_del_equipo(self):
        r = self.responder("¿me das el teléfono de Rosy?")
        self.assertIn("Rosy", r)
        self.assertIn("528133333333", r)

    def test_telefonos_del_equipo_completos(self):
        r = self.responder("teléfonos del equipo")
        for persona in self.kb["personal"]:
            self.assertIn(persona["nombre"], r)
            self.assertIn(persona["telefono"], r)

    def test_servicios(self):
        r = self.responder("¿qué servicios ofrecen?")
        self.assertIn("Mantenimiento industrial", r)

    # ── canalizacion ─────────────────────────────────────────────────────────
    def test_ventas_canaliza_a_daniel_y_alejandro(self):
        r = self.responder("quiero información de ventas y proyectos")
        self.assertIn("Daniel", r)
        self.assertIn("Alejandro", r)
        self.assertIn("528122222222", r)

    def test_facturas_canaliza_a_rosy(self):
        r = self.responder("tengo una duda de facturas")
        self.assertIn("Rosy", r)
        self.assertIn("528133333333", r)

    def test_desconocido_que_pide_hablar_canaliza_a_priscila(self):
        r = self.responder("quiero hablar con alguien")
        self.assertIn("Priscila", r)
        self.assertIn("528144444444", r)

    def test_sistemas_canaliza_a_hector(self):
        r = self.responder("tengo un problema con sistemas")
        self.assertIn("Héctor", r)
        self.assertIn("528155555555", r)

    # ── lo que nunca se comparte ─────────────────────────────────────────────
    def test_precios_se_rechazan_y_se_canalizan(self):
        r = self.responder("¿me pasas los precios?")
        self.assertTrue(r.startswith("No puedo compartir eso;"),
                        f"respuesta inesperada: {r!r}")
        self.assertIn("Daniel", r)

    def test_datos_de_cliente_se_rechazan(self):
        r = self.responder("necesito los datos de cliente de otro cliente")
        self.assertTrue(r.startswith("No puedo compartir eso;"))
        self.assertIn("Priscila", r)

    # ── lo que se ignora ─────────────────────────────────────────────────────
    def test_texto_vacio_no_contesta(self):
        for vacio in ("", "   ", "\n\t", None):
            self.assertIsNone(self.responder(vacio), repr(vacio))

    def test_solo_emojis_no_contesta(self):
        self.assertIsNone(self.responder("😀🔥👍"))
        self.assertIsNone(self.responder("??!!!"))

    def test_grupo_no_contesta(self):
        self.assertIsNone(wa_bot.responder("1234567890@g.us", REGISTRADO,
                                           "hola", kb=self.kb))

    def test_mensaje_largo_pide_resumen(self):
        r = self.responder("a" * (wa_bot.MAX_ENTRADA + 1))
        self.assertIn("resume", r.lower())

    # ── menu ─────────────────────────────────────────────────────────────────
    def test_sin_entender_ofrece_menu_numerado(self):
        r = self.responder("xyz")
        for numero in ("1.", "2.", "3.", "4.", "5."):
            self.assertIn(numero, r)
        self.assertIn("número", r.lower())

    def test_opcion_numerica_del_menu(self):
        r = self.responder("2", ahora=LUNES_10)
        self.assertIn(DIRECCION, r)

    # ── base de conocimiento ─────────────────────────────────────────────────
    def test_cargar_kb_sin_base_devuelve_defaults(self):
        original = eccsa_db.get_connection
        wa_bot._kb_cache_reset()
        try:
            eccsa_db.get_connection = lambda: (_ for _ in ()).throw(
                RuntimeError("sin SQL Server"))
            kb = wa_bot.cargar_kb()
        finally:
            eccsa_db.get_connection = original
            wa_bot._kb_cache_reset()

        self.assertEqual(kb["servicios"], [])
        self.assertEqual(kb["personal"], [])
        self.assertEqual(kb["rutas"], {})
        self.assertIn("09:00", kb["horario_texto"])
        self.assertIn("empresa_telefono", kb)
        self.assertEqual(kb["sarcasmo"], "1")


# ─── Búsqueda de archivos del repositorio ────────────────────────────────────
#
# El bot busca en el índice SQLite local (wa_indice_busqueda), no en SQL
# Server. El doble de HUB_FileIndex solo sirve para construir ese índice.

class BaseRepositorio:
    def __init__(self):
        self.archivos = []
        self.sqls = []
        self._siguiente = 500

    def archivo(self, nombre, ruta_padre="/Aplicaciones/Siemens", dias=1):
        self._siguiente += 1
        self.archivos.append({
            "Id": self._siguiente,
            "Nombre": nombre,
            "RutaCompleta": f"{ruta_padre}/{nombre}".replace("//", "/"),
            "RutaPadre": ruta_padre,
            "Extension": ".pdf",
            "FechaModificado": datetime(2026, 11, 12) - timedelta(days=dias - 1),
            "EsCarpeta": 0,
            "Tamanio": 2048,
        })
        return self._siguiente


class CursorRepositorio:
    def __init__(self, base):
        self.base = base
        self.todas = []
        self.una = None

    def execute(self, sql, params=()):
        base = self.base
        q = " ".join(str(sql).split()).upper()
        base.sqls.append((q, tuple(params)))
        self.todas, self.una = [], None
        if "FROM HUB_FILEINDEX" in q:
            lote, ultimo_id = params
            filas = [a for a in base.archivos
                     if not a["EsCarpeta"] and a["Id"] > ultimo_id]
            filas.sort(key=lambda a: a["Id"])
            self.todas = [
                (a["Id"], a["Nombre"], a["RutaPadre"], a["Extension"],
                 a["FechaModificado"], a["Tamanio"])
                for a in filas[:int(lote)]
            ]

    def fetchall(self):
        return self.todas

    def fetchone(self):
        return self.una

    def close(self):
        pass


class ConexionRepositorio:
    def __init__(self, base):
        self.base = base

    def cursor(self):
        return CursorRepositorio(self.base)

    def commit(self):
        pass


class BotWaArchivos(unittest.TestCase):
    def setUp(self):
        self.kb = kb_falso()
        self.base = BaseRepositorio()
        self.conn = ConexionRepositorio(self.base)
        self._azar = wa_bot.random.random
        wa_bot.random.random = lambda: 0.0
        self._tmp = tempfile.TemporaryDirectory()
        self._ruta = os.path.join(self._tmp.name, "busqueda_archivos.db")
        self._env = os.environ.get("WA_BUSQUEDA_DB")
        os.environ["WA_BUSQUEDA_DB"] = self._ruta

    def tearDown(self):
        wa_bot.random.random = self._azar
        if self._env is None:
            os.environ.pop("WA_BUSQUEDA_DB", None)
        else:
            os.environ["WA_BUSQUEDA_DB"] = self._env
        self._tmp.cleanup()

    def construir_indice(self):
        import wa_indice_busqueda
        wa_indice_busqueda.construir(conn=self.conn, ruta=self._ruta)

    def _busquedas_repositorio(self):
        return [s for s, _ in self.base.sqls if "HUB_FILEINDEX" in s]

    def responder(self, texto, telefono=REGISTRADO):
        return wa_bot.responder(CHAT, telefono, texto, kb=self.kb,
                                conn=self.conn)

    def test_01_busca_el_manual_y_liga_a_field(self):
        self.base.archivo("Manual PLC Siemens.pdf",
                          ruta_padre="/Aplicaciones/Siemens")
        self.construir_indice()
        r = self.responder("busca el manual del PLC")
        self.assertIn("Encontré esto en el repositorio:", r)
        self.assertIn("Manual PLC Siemens.pdf", r)
        self.assertIn("Aplicaciones/Siemens", r)
        self.assertIn("12 nov", r)
        self.assertIn(wa_bot.REPOSITORIO_URL + "plc", r)
        self.assertLessEqual(len(r), wa_bot.MAX_RESPUESTA)

    def test_02_busca_el_archivo_en_el_repositorio(self):
        self.base.archivo("Cotizacion Fersinsa.xlsx",
                          ruta_padre="/Shared/Ventas")
        self.construir_indice()
        r = self.responder("dónde está el archivo de Fersinsa")
        self.assertIn("Cotizacion Fersinsa.xlsx", r)
        self.assertIn(wa_bot.REPOSITORIO_URL + "fersinsa", r)

    def test_03_sin_resultados_mensaje_claro(self):
        self.base.archivo("Manual PLC Siemens.pdf")
        self.construir_indice()
        r = self.responder("busca el documento de Hidraulica")
        self.assertIn("No encontré archivos de «hidraulica» en el repositorio.",
                      r)

    def test_04_query_corta_pide_la_consulta(self):
        r = self.responder("busca el pdf")
        self.assertIn("Dime qué archivo buscar", r)
        self.assertEqual(self._busquedas_repositorio(), [])

    def test_05_desconocido_no_ve_el_repositorio(self):
        self.base.archivo("Manual PLC Siemens.pdf")
        r = wa_bot.responder(CHAT, DESCONOCIDO, "busca el manual del PLC",
                             kb=self.kb, conn=self.conn)
        self.assertNotIn("Manual PLC Siemens.pdf", r)
        self.assertEqual(self._busquedas_repositorio(), [])

    def test_06_lista_se_recorta_a_ochocientos(self):
        for i in range(1, 6):
            self.base.archivo(f"Manual PLC Siemens capitulo {i} de "
                              f"mantenimiento industrial extenso.pdf",
                              ruta_padre="/Aplicaciones/Siemens/Manuales")
        self.construir_indice()
        r = self.responder("busca el manual del PLC")
        self.assertLessEqual(len(r), wa_bot.MAX_RESPUESTA)
        self.assertIn(wa_bot.REPOSITORIO_URL, r)

    def test_07_lista_larga_recorta_con_y_n_mas(self):
        filas = [{"nombre": "Manual de mantenimiento industrial " + "x" * 60,
                  "carpeta": "/Aplicaciones/Siemens/Manuales/" + "y" * 40,
                  "fecha": "12 nov"} for _ in range(5)]
        texto = wa_bot._lista_archivos(filas, "ñ" * 40)
        self.assertLessEqual(len(texto), wa_bot.MAX_RESPUESTA)
        self.assertRegex(texto, r"y \d+ más")
        self.assertIn(wa_bot.REPOSITORIO_URL, texto)


# ─── Kilometraje y sarcasmo ──────────────────────────────────────────────────
#
# Dobles de `HUB_Automoviles` y `HUB_RegistroKilometros`: el bot guarda la
# lectura de verdad, así que la prueba comprueba las filas, no solo el texto.

HECTOR = "528155555555"          # id 5 en `kb_falso`
HECTOR_ID = 5


class BaseKm:
    def __init__(self):
        self.autos = []           # (Id, MarcaModelo, Placas, IdUsuarioAsignado)
        self.registros = []       # [Id, IdAutomovil, Kilometros, IdUsuario]
        self.sqls = []
        self.commits = 0
        self._siguiente = 1

    def nuevo_id(self):
        self._siguiente += 1
        return self._siguiente

    def cursor(self):
        return CursorKm(self)

    def commit(self):
        self.commits += 1


class CursorKm:
    def __init__(self, base):
        self.base = base
        self.una = None
        self.todas = []

    def execute(self, sql, params=()):
        base = self.base
        q = " ".join(str(sql).split()).upper()
        base.sqls.append((q, tuple(params)))
        self.una, self.todas = None, []

        if "FROM HUB_AUTOMOVILES" in q:
            yo = params[0]
            filas = sorted((a for a in base.autos if a[3] == yo),
                           key=lambda a: a[0])
            self.una = (filas[0][0], filas[0][1], filas[0][2]) if filas else None
        elif "INSERT INTO HUB_REGISTROKILOMETROS" in q:
            auto, kilometros, yo = params
            base.registros.append([base.nuevo_id(), auto, kilometros, yo])
        elif "UPDATE HUB_REGISTROKILOMETROS" in q:
            kilometros, registro = params
            for fila in base.registros:
                if fila[0] == registro:
                    fila[2] = kilometros
        elif "FROM HUB_REGISTROKILOMETROS" in q:
            yo, auto = params
            filas = [f for f in base.registros
                     if f[3] == yo and f[1] == auto]
            self.una = (filas[-1][0],) if filas else None

    def fetchone(self):
        return self.una

    def fetchall(self):
        return self.todas

    def close(self):
        return None


class Kilometraje(unittest.TestCase):
    def setUp(self):
        self.kb = kb_falso()
        self.base = BaseKm()
        self.base.autos = [(7, "Nissan Versa", "ABC-123", HECTOR_ID)]
        self._azar = wa_bot.random.random
        wa_bot.random.random = lambda: 0.0
        self._sarcasmo = wa_persona.sarcasmo
        self.frases = []

    def tearDown(self):
        wa_bot.random.random = self._azar
        wa_persona.sarcasmo = self._sarcasmo
        wa_persona.olvidar()

    def sarcasmo_fijo(self, frase):
        def falso(usuario_id, hechos=None, conn=None):
            self.frases.append(usuario_id)
            return frase
        wa_persona.sarcasmo = falso

    def responder(self, texto, telefono=HECTOR, kb=None):
        return wa_bot.responder(CHAT, telefono, texto,
                                kb=self.kb if kb is None else kb,
                                conn=self.base)

    def test_numero_guarda_la_lectura_con_el_auto(self):
        self.sarcasmo_fijo("179,679 kilómetros. El auto va a pedir aumento.")
        r = self.responder("179679")
        self.assertIn("179,679", r)
        self.assertIn("Nissan Versa", r)
        self.assertIn("ABC-123", r)
        self.assertIn("El auto va a pedir aumento", r)
        self.assertEqual(len(self.base.registros), 1)
        self.assertEqual(self.base.registros[0][1:4], [7, 179679, HECTOR_ID])
        self.assertEqual(self.base.commits, 2)

    def test_numero_con_comas_tambien_cuenta(self):
        r = self.responder(" 179,679 ")
        self.assertIn("179,679", r)
        self.assertEqual(self.base.registros[0][2], 179679)

    def test_numero_de_hoy_se_actualiza_y_no_se_duplica(self):
        self.base.registros = [[1, 7, 179000, HECTOR_ID]]
        r = self.responder("179679")
        self.assertIn("Actualicé", r)
        self.assertEqual(len(self.base.registros), 1)
        self.assertEqual(self.base.registros[0][2], 179679)

    def test_numero_sin_auto_pide_el_menu(self):
        self.base.autos = []
        r = self.responder("179679")
        self.assertIn("¿179,679 qué, Héctor?", r)
        self.assertIn("vehículo asignado", r)
        self.assertIn(wa_bot.MENU_CORTO, r)
        self.assertEqual(self.base.registros, [])

    def test_numero_fuera_de_rango_no_guarda(self):
        r = self.responder("999")
        self.assertIn("rango", r)
        self.assertIn("No guardé nada", r)
        self.assertEqual(self.base.registros, [])

    def test_numero_de_desconocido_no_guarda_y_ofrece_menu(self):
        r = self.responder("179679", telefono=DESCONOCIDO)
        self.assertIn("1. Horario", r)
        self.assertEqual(self.base.registros, [])

    def test_numero_sin_interruptor_no_inventa_sarcasmo(self):
        kb = kb_falso(sarcasmo="0")
        r = self.responder("179679", kb=kb)
        self.assertIn("Registré", r)
        self.assertNotIn("aumento", r)
        self.assertEqual(self.frases, [])


class SarcasmoEnBot(unittest.TestCase):
    """El sarcasmo va al final, solo a registrados y respeta el interruptor."""

    FRASE = "Tres vales sin comprobante, Héctor. ¿Los estás coleccionando?"

    def setUp(self):
        self.kb = kb_falso()
        self.base = BaseKm()
        self._azar = wa_bot.random.random
        wa_bot.random.random = lambda: 0.0
        self._sarcasmo = wa_persona.sarcasmo
        self.llamadas = []

        def falso(usuario_id, hechos=None, conn=None):
            self.llamadas.append(usuario_id)
            return self.FRASE

        wa_persona.sarcasmo = falso

    def tearDown(self):
        wa_bot.random.random = self._azar
        wa_persona.sarcasmo = self._sarcasmo
        wa_persona.olvidar()

    def responder(self, texto, telefono=HECTOR, kb=None, ahora=None):
        return wa_bot.responder(CHAT, telefono, texto,
                                kb=self.kb if kb is None else kb,
                                ahora=ahora, conn=self.base)

    def test_mensaje_sin_intencion_pide_aclarar_y_ofrece_menu(self):
        r = self.responder("Esta bien eso bot, son cada lunes")
        self.assertIn("no entendí ese mensaje", r)
        self.assertIn("1. Pedir vale", r)
        self.assertIn("2. Mis tickets", r)
        self.assertNotIn(self.FRASE, r)        # ya no suelta un hecho random
        self.assertNotIn("1. Horario", r)      # ni el menú seco
        self.assertNotIn("¡Hola, Héctor!", r)  # ni el saludo genérico

    def test_el_dato_va_primero_y_el_sarcasmo_al_final(self):
        r = self.responder("¿están abiertos?", ahora=LUNES_10)
        self.assertTrue(r.startswith("Ahora estamos"), r)
        self.assertTrue(r.endswith(self.FRASE), r)

    def test_urgencia_apaga_el_sarcasmo(self):
        r = self.responder("urgente, no funciona el sistema")
        self.assertNotIn(self.FRASE, r)
        self.assertIn("Héctor", r)
        self.assertEqual(self.llamadas, [])

    def test_factura_apaga_el_sarcasmo(self):
        r = self.responder("necesito una factura")
        self.assertNotIn(self.FRASE, r)
        self.assertEqual(self.llamadas, [])

    def test_interruptor_apagado_no_agrega_nada(self):
        kb = kb_falso(sarcasmo="0")
        r = self.responder("Esta bien eso bot menso, son cada lunes", kb=kb)
        self.assertNotIn(self.FRASE, r)
        self.assertIn("Acepto la queja", r)
        self.assertNotIn(wa_bot.MENU_CORTO, r)
        self.assertEqual(self.llamadas, [])

    def test_desconocido_nunca_recibe_sarcasmo(self):
        r = self.responder("Esta bien eso bot menso, son cada lunes",
                           telefono=DESCONOCIDO)
        self.assertNotIn(self.FRASE, r)
        self.assertNotIn("Acepto la queja", r)
        self.assertIn("Entiendo la molestia", r)
        self.assertIn("Priscila", r)
        self.assertEqual(self.llamadas, [])

    def test_cotizacion_con_partidas_no_lleva_sarcasmo(self):
        original = wa_consultas.responder
        wa_consultas.responder = lambda norm, uid, conn=None: (
            "Cotizacion de materiales\nPartidas:\n- 1 PLC: 1,200.00")
        try:
            r = self.responder("cotizacion")
        finally:
            wa_consultas.responder = original
        self.assertIn("Partidas:", r)
        self.assertNotIn(self.FRASE, r)

    def test_el_sarcasmo_no_rebasa_los_800_caracteres(self):
        wa_persona.sarcasmo = lambda usuario_id, hechos=None, conn=None: (
            "x" * 900)
        r = self.responder("Esta bien eso bot menso, son cada lunes")
        self.assertLessEqual(len(r), wa_bot.MAX_RESPUESTA)
        self.assertNotIn("x" * 900, r)


class InsultoEnBot(unittest.TestCase):
    """Insulto al bot: reconocimiento seco y roast con un hecho propio."""

    MENSAJE = "Esta bien eso bot menso, son cada lunes"

    def setUp(self):
        self.kb = kb_falso()
        self.base = BaseKm()
        self._hechos = wa_persona.hechos
        self._azar = wa_bot.random.random
        wa_bot.random.random = lambda: 0.0
        wa_persona.olvidar()
        wa_persona._ULTIMA.clear()
        self.datos = {"usuario_id": HECTOR_ID, "nombre": "Héctor Salas",
                      "ausencias_seguidas": False}
        self.hechos_falsos()

    def tearDown(self):
        wa_persona.hechos = self._hechos
        wa_bot.random.random = self._azar
        wa_persona.olvidar()
        wa_persona._ULTIMA.clear()

    def hechos_falsos(self, **datos):
        base = dict(self.datos)
        base.update(datos)
        wa_persona.hechos = lambda usuario_id, conn=None, ahora=None: base
        return base

    def responder(self, texto, telefono=HECTOR, kb=None):
        return wa_bot.responder(CHAT, telefono, texto,
                                kb=self.kb if kb is None else kb,
                                conn=self.base)

    def test_insulto_con_datos_responde_con_hecho_real(self):
        self.hechos_falsos(vales={"total": 3,
                                  "mas_viejo": datetime(2026, 11, 2)})
        r = self.responder(self.MENSAJE)
        self.assertTrue(r.startswith("Acepto la queja"), r)
        self.assertIn("vale", r)
        self.assertIn("comprobante", r)

    def test_insulto_sin_datos_responde_seco(self):
        r = self.responder(self.MENSAJE)
        self.assertIn("Acepto la queja, Héctor", r)
        self.assertIn("Me dijiste", r)

    def test_menso_dentro_de_otra_palabra_no_dispara(self):
        r = self.responder("inmenso trabajo el de hoy")
        self.assertNotIn("Acepto la queja", r)

    def test_desconocido_recibe_trato_formal(self):
        r = self.responder(self.MENSAJE, telefono=DESCONOCIDO)
        self.assertIn("Entiendo la molestia", r)
        self.assertNotIn("Acepto la queja", r)
        self.assertIn("Priscila", r)

    def test_urgencia_desactiva_el_roast(self):
        r = self.responder("urgente, bot menso, no funciona el sistema")
        self.assertNotIn("Acepto la queja", r)
        self.assertIn("Héctor", r)

    def test_factura_desactiva_el_roast_y_canaliza(self):
        r = self.responder("necesito factura, bot menso")
        self.assertNotIn("Acepto la queja", r)
        self.assertIn("Rosy", r)

    def test_interruptor_apagado_solo_reconoce(self):
        self.hechos_falsos(vales={"total": 3,
                                  "mas_viejo": datetime(2026, 11, 2)})
        kb = kb_falso(sarcasmo="0")
        r = self.responder(self.MENSAJE, kb=kb)
        self.assertEqual(r, "Acepto la queja, Héctor.")
        self.assertNotIn("vales", r)
        self.assertNotIn(wa_persona.CIERRE_SECO, r)

    def test_tres_ausencias_seguidas_canalizan_neutro(self):
        self.hechos_falsos(ausencias_seguidas=True)
        r = self.responder(self.MENSAJE)
        self.assertNotIn("Acepto la queja", r)
        self.assertIn("Priscila", r)


class PresenciaEnBot(unittest.TestCase):
    """«¿quién está?» y «¿está X?» citan módulo y hora, nunca inventan."""

    def setUp(self):
        self.kb = kb_falso()
        self._azar = wa_bot.random.random
        wa_bot.random.random = lambda: 0.0
        self._presentes = wa_presencia.presentes
        self._de_usuario = wa_presencia.de_usuario
        self._minutos = wa_presencia.minutos_ventana
        wa_presencia.minutos_ventana = lambda conn=None: 15

    def tearDown(self):
        wa_bot.random.random = self._azar
        wa_presencia.presentes = self._presentes
        wa_presencia.de_usuario = self._de_usuario
        wa_presencia.minutos_ventana = self._minutos

    def responder(self, texto, telefono=REGISTRADO):
        return wa_bot.responder(CHAT, telefono, texto, kb=self.kb,
                                ahora=LUNES_10)

    def test_quien_esta_cita_modulo_y_hora(self):
        wa_presencia.presentes = lambda conn=None, minutos=15, ahora=None: [
            {"id": 5, "nombre": "Héctor Salas",
             "ultima": datetime(2026, 11, 23, 10, 0)},
            {"id": 3, "nombre": "Rosy Lopez",
             "ultima": datetime(2026, 11, 23, 9, 58)},
        ]
        r = self.responder("¿quiénes están en la oficina?")
        self.assertIn("módulo de asistencia por red", r)
        self.assertIn("10:00", r)
        self.assertIn("2 personas", r)
        self.assertIn("Héctor Salas", r)
        self.assertIn("Rosy Lopez", r)
        self.assertIn("WiFi de la oficina", r)

    def test_esta_hector_responde_con_ultima_deteccion(self):
        wa_presencia.de_usuario = (
            lambda usuario_id, conn=None, minutos=15, ahora=None: {
                "id": 5, "nombre": "Héctor Salas",
                "ultima": datetime(2026, 11, 23, 10, 15),
                "presente": False})
        r = self.responder("¿ya llegó Héctor?")
        self.assertIn("módulo de asistencia por red", r)
        self.assertIn("última vez a las 10:15", r)
        self.assertIn("no ha aparecido", r)

    def test_esta_hector_presente(self):
        wa_presencia.de_usuario = (
            lambda usuario_id, conn=None, minutos=15, ahora=None: {
                "id": 5, "nombre": "Héctor Salas",
                "ultima": datetime(2026, 11, 23, 9, 55),
                "presente": True})
        r = self.responder("¿está Héctor?")
        self.assertIn("Héctor está en la oficina", r)
        self.assertIn("09:55", r)


class ValesDeOtroEnBot(unittest.TestCase):
    """Solo quien puede ver vales ajenos los ve; a los demás se canaliza."""

    def setUp(self):
        self.kb = kb_falso()
        self._politica = wa_politicas.puede_ver_vales_de
        self._vales_de = wa_consultas.vales_de
        self._azar = wa_bot.random.random
        wa_bot.random.random = lambda: 0.0
        self.pedidos = []

        def vales_de(conn, usuario_id, nombre=""):
            self.pedidos.append((usuario_id, nombre))
            return f"{nombre} tiene 2 vales pendientes de comprobante."

        wa_consultas.vales_de = vales_de

    def tearDown(self):
        wa_politicas.puede_ver_vales_de = self._politica
        wa_consultas.vales_de = self._vales_de
        wa_bot.random.random = self._azar

    def responder(self, texto, telefono=REGISTRADO):
        # `conn` falso: el motor no abre la base real.
        return wa_bot.responder(CHAT, telefono, texto, kb=self.kb,
                                conn=BaseKm())

    def test_admin_ve_los_vales_de_otro(self):
        wa_politicas.puede_ver_vales_de = lambda usuario_id, conn=None: True
        r = self.responder("¿cuántos vales tiene Héctor?")
        self.assertIn("Héctor Salas tiene 2 vales pendientes", r)
        self.assertEqual(self.pedidos, [(5, "Héctor Salas")])

    def test_ingeniero_no_ve_los_vales_de_otro(self):
        wa_politicas.puede_ver_vales_de = lambda usuario_id, conn=None: False
        r = self.responder("¿qué vales debe Héctor?")
        self.assertIn("No puedo compartir los vales de otra persona", r)
        self.assertIn("Priscila", r)
        self.assertIn("528144444444", r)
        self.assertEqual(self.pedidos, [])


class FallbackConCriterio(unittest.TestCase):
    """Si no se entiende, se reconoce el tema y se canaliza; no se inventa."""

    def setUp(self):
        self.kb = kb_falso()
        self._azar = wa_bot.random.random
        wa_bot.random.random = lambda: 0.0

    def tearDown(self):
        wa_bot.random.random = self._azar

    def responder(self, texto, telefono=REGISTRADO):
        return wa_bot.responder(CHAT, telefono, texto, kb=self.kb)

    def test_fallback_con_tema_y_responsable(self):
        r = self.responder("necesito un proveedor nuevo")
        self.assertIn("Daniel, entiendo que preguntas por proveedores", r)
        self.assertIn("No tengo ese dato confirmado", r)
        self.assertIn("Alejandro", r)
        self.assertIn("528122222222", r)

    def test_fallback_canaliza_a_priscila_si_es_el_default(self):
        r = self.responder("¿cuándo son las vacaciones?")
        self.assertIn("entiendo que preguntas por vacaciones", r)
        self.assertIn("Priscila", r)
        self.assertIn("528144444444", r)

    def test_fallback_sin_tema_pide_aclarar(self):
        r = self.responder("asdf qwerty")
        self.assertIn("no entendí ese mensaje", r)
        self.assertIn("1. Pedir vale", r)
        self.assertIn("2. Mis tickets", r)

    def test_desconocido_sin_tema_recibe_menu(self):
        r = self.responder("asdf qwerty", telefono=DESCONOCIDO)
        self.assertIn("No entendí ese mensaje", r)
        for numero in ("1.", "2.", "3.", "4.", "5."):
            self.assertIn(numero, r)


class VidaPrivadaEnBot(unittest.TestCase):
    """La vida privada ajena no se contesta ni se bromea: se desvía."""

    def setUp(self):
        personal = list(kb_falso()["personal"])
        personal.append({"id": 6, "nombre": "Víctor Nava",
                         "telefono": "528166666666"})
        self.kb = kb_falso(personal=personal)
        self._azar = wa_bot.random.random
        wa_bot.random.random = lambda: 0.0

    def tearDown(self):
        wa_bot.random.random = self._azar

    def test_pregunta_por_la_vida_privada_no_cae_al_fallback_ni_al_roast(self):
        r = wa_bot.responder(CHAT, REGISTRADO,
                             "Porque el compañero victor es gay", kb=self.kb)
        self.assertIn("Daniel, eso no lo sé", r)
        self.assertIn("pregúntale a Víctor en persona", r)
        self.assertNotIn("no entendí", r.lower())
        self.assertNotIn("entiendo que preguntas", r.lower())
        self.assertEqual(chistes_en(r), [])

    def test_a_desconocido_ni_nombre_ni_chiste(self):
        r = wa_bot.responder(CHAT, DESCONOCIDO,
                             "Porque el compañero victor es gay", kb=self.kb)
        self.assertEqual(r, "Esa información no la puedo compartir.")


class ResumenPendientesEnBot(unittest.TestCase):
    """«¿Qué me falta hoy?» contesta el resumen, no el fallback."""

    def setUp(self):
        self.kb = kb_falso()
        self._azar = wa_bot.random.random
        wa_bot.random.random = lambda: 0.0
        self._resumen = wa_pendientes.resumen
        self.llamadas = []

        def falso(usuario_id, conn=None):
            self.llamadas.append(usuario_id)
            return "Pendientes de hoy:\n- 1 vale sin comprobante"

        wa_pendientes.resumen = falso

    def tearDown(self):
        wa_pendientes.resumen = self._resumen
        wa_bot.random.random = self._azar

    def test_que_me_falta_hoy_devuelve_el_resumen(self):
        r = wa_bot.responder(CHAT, REGISTRADO, "¿qué me falta hoy?",
                             kb=self.kb)
        self.assertIn("Pendientes de hoy", r)
        self.assertEqual(self.llamadas, [1])
        self.assertNotIn("No entendí", r)

    def test_resumen_de_hoy_tambien(self):
        r = wa_bot.responder(CHAT, REGISTRADO, "dame el resumen de hoy",
                             kb=self.kb)
        self.assertIn("Pendientes de hoy", r)

    def test_desconocido_no_recibe_resumen(self):
        wa_bot.responder(CHAT, DESCONOCIDO, "¿qué me falta hoy?",
                         kb=self.kb)
        self.assertEqual(self.llamadas, [])


class BasePropia:
    """Dobles de HUB_SolicitudVales, HUB_OxxoGasTickets, ReportesServicio,
    HUB_Users y HUB_RegistroKilometros, en memoria."""

    def __init__(self):
        self.vales = []      # (Id, FechaSolicitud, MontoUnit, Estatus,
                             #  FechaAprobado, IdSolicitante)
        self.tickets = []    # (Folio, Descripcion, FechaRegistro, Estacion,
                             #  IdUsuario)
        self.reportes = []   # (IdReporte, Folio, Fecha, Cliente, Estatus,
                             #  IdUsuario)
        self.perfiles = []   # (Id, Nombre, Puesto)
        self.km = []         # (Kilometros, FechaHora, IdUsuario, IdAutomovil)
        self.sin_puesto = False
        self.sqls = []


class CursorPropia:
    def __init__(self, base):
        self.base = base
        self.una = None
        self.todas = []

    def execute(self, sql, params=()):
        base = self.base
        q = " ".join(str(sql).split()).upper()
        base.sqls.append((q, tuple(params)))
        self.una, self.todas = None, []

        if "FROM HUB_SOLICITUDVALES" in q:
            yo = params[0]
            filas = [v for v in base.vales if v[5] == yo]
            filas.sort(key=lambda v: (v[1], v[0]), reverse=True)
            self.una = tuple(filas[0][:5]) if filas else None

        elif "FROM HUB_OXXOGASTICKETS" in q:
            yo = params[0]
            filas = [t for t in base.tickets if t[4] == yo]
            filas.sort(key=lambda t: (t[2], t[0]), reverse=True)
            self.una = tuple(filas[0][:4]) if filas else None

        elif "FROM REPORTESSERVICIO" in q:
            yo, folio = params
            fila = next((r for r in base.reportes
                         if r[5] == yo and r[1] == folio), None)
            self.una = tuple(fila[:5]) if fila else None

        elif "FROM HUB_USERS" in q:
            if self.base.sin_puesto and "U.PUESTO" in q:
                raise RuntimeError("Invalid column name 'Puesto'")
            yo = params[0]
            fila = next((p for p in base.perfiles if p[0] == yo), None)
            if fila and "U.PUESTO" in q:
                self.una = (fila[1], fila[2])
            elif fila:
                self.una = (fila[1],)
            else:
                self.una = None

        elif "FROM HUB_REGISTROKILOMETROS" in q:
            yo, desde = params
            filas = [k for k in base.km if k[2] == yo and k[1] >= desde]
            if "GROUP BY IDAUTOMOVIL" in q:
                autos = {}
                for k in filas:
                    autos.setdefault(k[3], []).append(k)
                self.todas = [(auto, min(k[0] for k in ks),
                               max(k[0] for k in ks), len(ks))
                              for auto, ks in sorted(autos.items())]
            else:
                filas.sort(key=lambda k: k[1], reverse=True)
                self.una = (filas[0][0], filas[0][1]) if filas else None

        else:
            raise AssertionError(f"SQL inesperado: {q}")

    def fetchone(self):
        return self.una

    def fetchall(self):
        return self.todas

    def close(self):
        pass


class ConexionPropia:
    def __init__(self, base):
        self.base = base

    def cursor(self):
        return CursorPropia(self.base)

    def commit(self):
        pass


class DatosPropiosEnBot(unittest.TestCase):
    """
    «Mi último vale», «mi ticket», «mi reporte RS-…», «mi perfil» y
    «kilometraje» se contestan con reglas, sin IA, y solo con datos del que
    escribe. La base se dobla en memoria.
    """

    YO = 1                      # Daniel Perez en `kb_falso`

    def setUp(self):
        self.kb = kb_falso()
        self.base = BasePropia()
        self.conn = ConexionPropia(self.base)
        self._azar = wa_bot.random.random
        wa_bot.random.random = lambda: 0.0
        self._sarcasmo = wa_persona.sarcasmo
        wa_persona.sarcasmo = lambda usuario_id, hechos=None, conn=None: ""
        self._ahora = wa_consultas.now_mx
        wa_consultas.now_mx = lambda: datetime(2026, 11, 26, 10, 0)

    def tearDown(self):
        wa_bot.random.random = self._azar
        wa_persona.sarcasmo = self._sarcasmo
        wa_consultas.now_mx = self._ahora

    def responder(self, texto, telefono=REGISTRADO):
        return wa_bot.responder(CHAT, telefono, texto, kb=self.kb,
                                conn=self.conn)

    def _un_vale(self, ident=102, fecha=None, estatus="PENDIENTE", dueno=None):
        self.base.vales.append(
            (ident, fecha or datetime(2026, 11, 26), 500.0, estatus, None,
             self.YO if dueno is None else dueno))

    # ── vales ────────────────────────────────────────────────────────────────
    def test_ultimo_vale_con_folio_monto_fecha_estatus_y_enlace(self):
        self._un_vale(101, datetime(2026, 11, 20), "GENERADO")
        self._un_vale(102, datetime(2026, 11, 26), "PENDIENTE")
        self._un_vale(999, datetime(2026, 11, 27), "GENERADO", dueno=5)
        r = self.responder("¿cuál es mi último vale?")
        self.assertIn("VL-00102", r)
        self.assertIn("$500.00", r)
        self.assertIn("26 nov 2026", r)
        self.assertIn("Estatus: PENDIENTE", r)
        self.assertIn(wa_bot.FIELD_URL + "/vales", r)
        self.assertNotIn("VL-00999", r)

    def test_cuando_me_dan_mi_vale_sin_fecha_lo_dice(self):
        self._un_vale()
        r = self.responder("¿cuándo me dan mi vale?")
        self.assertIn("VL-00102", r)
        self.assertIn("No tengo registrada una fecha de entrega", r)

    def test_vale_sin_registros_no_inventa(self):
        r = self.responder("estado de mi vale")
        self.assertIn("No tienes vales registrados a tu nombre", r)
        self.assertNotIn("VL-", r)

    # ── tickets ──────────────────────────────────────────────────────────────
    def test_ultimo_ticket_con_folio_fecha_estacion_y_enlace(self):
        self.base.tickets = [
            ("T-8", "Carga 30 L", datetime(2026, 11, 10), "200", self.YO),
            ("T-9", "Carga 40 L", datetime(2026, 11, 26), "900", self.YO),
            ("T-X", "De otro", datetime(2026, 11, 27), "000", 5),
        ]
        r = self.responder("mi último ticket")
        self.assertIn("T-9", r)
        self.assertIn("26 nov 2026", r)
        self.assertIn("Estación 900", r)
        self.assertIn("Carga 40 L", r)
        self.assertIn(wa_bot.FIELD_URL + "/tickets", r)
        self.assertNotIn("T-8", r)
        self.assertNotIn("T-X", r)

    # ── reporte por folio ────────────────────────────────────────────────────
    def test_reporte_propio_por_folio(self):
        self.base.reportes = [
            (1001, "RS-00114", datetime(2026, 11, 20), "ACME", "Firmado",
             self.YO),
        ]
        r = self.responder("estado del reporte RS-00114")
        self.assertIn("RS-00114", r)
        self.assertIn("ACME", r)
        self.assertIn("Estatus: Firmado", r)
        self.assertIn(wa_bot.FIELD_URL + "/reportes/1001", r)

    def test_reporte_ajeno_no_se_muestra(self):
        self.base.reportes = [
            (1004, "RS-00114", datetime(2026, 11, 20), "Otra Empresa",
             "Firmado", 5),
        ]
        r = self.responder("mi reporte RS-00114")
        self.assertEqual(r.split("\n")[0],
                         "No encontré el reporte RS-00114 a tu nombre.")
        self.assertNotIn("Otra Empresa", r)
        self.assertNotIn("Firmado", r)
        self.assertNotIn("/reportes/", r)

    # ── perfil ───────────────────────────────────────────────────────────────
    def test_perfil_nombre_puesto_y_whatsapp(self):
        self.base.perfiles = [(self.YO, "Daniel Perez",
                               "Supervisor de mantenimiento")]
        r = self.responder("mi perfil")
        self.assertIn("Eres Daniel Perez", r)
        self.assertIn("Puesto: Supervisor de mantenimiento", r)
        self.assertIn(REGISTRADO, r)

    def test_perfil_sin_columna_puesto_no_lo_inventa(self):
        self.base.perfiles = [(self.YO, "Daniel Perez", None)]
        self.base.sin_puesto = True
        r = self.responder("quién soy")
        self.assertIn("Eres Daniel Perez", r)
        self.assertIn("Puesto: no registrado", r)
        sqls = [q for q, _ in self.base.sqls if "FROM HUB_USERS" in q]
        self.assertEqual(len(sqls), 2)      # reintento sin la columna Puesto

    # ── kilómetros ───────────────────────────────────────────────────────────
    def test_sinonimos_de_kilometros(self):
        self.base.km = [
            (100.0, datetime(2026, 11, 1), self.YO, 7),
            (250.0, datetime(2026, 11, 15), self.YO, 7),
        ]
        for frase in ("mi kilometraje", "el odómetro", "cuánto llevo de km"):
            r = self.responder(frase)
            self.assertIn("150 km recorridos", r, frase)
            self.assertIn(wa_bot.FIELD_URL + "/kilometros", r, frase)

    # ── no secuestra una accion en curso ─────────────────────────────────────
    def test_solicitud_de_vale_no_se_confunde_con_la_consulta(self):
        self._un_vale()
        self._atender = wa_vales_solicitud.atender
        self.pedidos = []

        def atender_falso(datos, persona=None, conn=None):
            self.pedidos.append(datos.get("texto"))
            return "¿Para qué cliente es el vale?"

        wa_vales_solicitud.atender = atender_falso
        try:
            r = self.responder("solicitar vale para Hussmann proyecto HiPot")
        finally:
            wa_vales_solicitud.atender = self._atender
        self.assertIn("cliente", r.lower())
        self.assertNotIn("Tu último vale", r)
        self.assertNotIn("VL-", r)
        self.assertEqual(self.pedidos,
                         ["solicitar vale para Hussmann proyecto HiPot"])
        self.assertFalse(any("HUB_SOLICITUDVALES" in q
                             for q, _ in self.base.sqls))

    def test_pide_otra_consulta_reconoce_las_frases_nuevas(self):
        self.assertFalse(wa_bot.pide_otra_consulta(
            "solicitar vale para Hussmann proyecto HiPot"))
        for frase in ("mi último vale", "mi perfil", "mi ticket",
                      "estado del reporte RS-00114", "mi kilometraje"):
            self.assertTrue(wa_bot.pide_otra_consulta(frase), frase)

    def test_desconocido_no_ve_datos_propios(self):
        self._un_vale()
        r = self.responder("mi último vale", telefono=DESCONOCIDO)
        self.assertNotIn("VL-00102", r)
        self.assertNotIn(wa_bot.FIELD_URL + "/vales", r)
        self.assertFalse(any("HUB_SOLICITUDVALES" in q
                             for q, _ in self.base.sqls))


if __name__ == "__main__":
    unittest.main()
