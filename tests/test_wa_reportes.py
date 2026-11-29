"""
Pruebas de los reportes de servicio por WhatsApp (wa_reportes.py).

Lo que se vigila:

  · que el alta pida cliente, máquina, descripción y técnicos;
  · que muestre el resumen y solo con «sí» inserte (estado 'Borrador');
  · que las fotos del chat se adjunten al reporte al confirmar;
  · que «cancelar» cierre el flujo sin escribir;
  · que el cierre valide que el reporte sea del técnico y pida la
    descripción si falta, y que deje el estado 'Completado' + enlace del PDF;
  · que la liga de firma devuelva el enlace y el texto para reenviar;
  · que el PDF devuelva su enlace;
  · que los recordatorios de sin firmar traigan folio, cliente, técnico,
    días y enlaces;
  · que un desconocido o un grupo nunca entren.

La base, el insertador, la firma, el PDF y los efectos se doblan: no se toca
SQL Server, no se crea un reporte real y no sale ningún aviso.

    python -m unittest tests.test_wa_reportes -v
"""
import datetime
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_reportes  # noqa: E402

CHAT = "528111111111@c.us"
PERSONA = {"id": 7, "nombre": "Daniel Perez", "telefono": "528111111111"}
OTRO = {"id": 9, "nombre": "Luis Ramos", "telefono": "528122222222"}
FOTO = {"id": 3, "ruta": "C:/tmp/foto.jpg", "mime": "image/jpeg",
        "nombre": "foto.jpg", "bytes": 1200}

REPORTE = {
    "IdReporte": 42, "Folio": "RS-00042", "Cliente": "Cementos del Norte",
    "Tecnico": "Daniel Perez", "DescripcionServicio": "Cambio de rodamiento",
    "MaquinaLinea": "Línea 3", "Estatus": "Borrador",
    "Fecha": datetime.date(2026, 11, 20), "FirmaConformidad": None,
}


class CursorFalso:
    def __init__(self, filas=None):
        self.filas = filas or []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, *args, **kwargs):
        pass

    def fetchone(self):
        return self.filas[0] if self.filas else None

    def fetchall(self):
        return self.filas


class ConexionFalsa:
    def __init__(self, filas=None):
        self.commits = 0
        self.rollbacks = 0
        self.filas = filas or []

    def cursor(self, *args, **kwargs):
        return CursorFalso(self.filas)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


def datos(texto=None):
    return {"chat_id": CHAT, "telefono": PERSONA["telefono"], "texto": texto,
            "tipo": "text"}


def datos_otro(texto=None):
    return {"chat_id": "528122222222@c.us", "telefono": OTRO["telefono"],
            "texto": texto, "tipo": "text"}


class ReportesWa(unittest.TestCase):
    def setUp(self):
        self.estado = None
        self.escritos = []
        self.insertados = []
        self.fotos = []
        self.cerrados = []
        self.descripciones = []
        self.firmas = []
        self.pdfs = []
        self.reportes = {"RS-00042": dict(REPORTE)}
        self.acceso = True
        self.conexion = ConexionFalsa()
        self._guardados = []
        self.doblar(wa_reportes, "_conexion", lambda: self.conexion)
        self.doblar(wa_reportes, "_leer_estado", self._leer_estado)
        self.doblar(wa_reportes, "_escribir_estado", self._escribir_estado)
        self.doblar(wa_reportes, "_crear_reporte", self._crear_reporte)
        self.doblar(wa_reportes, "_guardar_fotos", self._guardar_fotos)
        self.doblar(wa_reportes, "_cerrar_reporte", self._cerrar_reporte)
        self.doblar(wa_reportes, "_guarda_descripcion", self._guarda_descripcion)
        self.doblar(wa_reportes, "_reporte_por_folio", self._reporte_por_folio)
        self.doblar(wa_reportes, "_reporte_por_id", self._reporte_por_id)
        self.doblar(wa_reportes, "_tiene_acceso", self._tiene_acceso)
        self.doblar(wa_reportes, "_firma_reporte", self._firma_reporte)
        self.doblar(wa_reportes, "_pdf_reporte", self._pdf_reporte)
        self.doblar(wa_reportes, "_marcar_usados", lambda fotos, conn: None)
        self.doblar(wa_reportes, "_resolver_persona",
                    lambda telefono: PERSONA if telefono == PERSONA["telefono"]
                    else None)

    def tearDown(self):
        for obj, nombre, original in reversed(self._guardados):
            setattr(obj, nombre, original)

    def doblar(self, obj, nombre, valor):
        self._guardados.append((obj, nombre, getattr(obj, nombre)))
        setattr(obj, nombre, valor)

    # ── dobles ──────────────────────────────────────────────────────────────
    def _leer_estado(self, chat_id, conn=None):
        if not self.estado:
            return None
        if self.estado.get("paso") in wa_reportes.FINALES:
            return None
        return self.estado

    def _escribir_estado(self, chat_id, id_usuario, paso, datos, conn=None,
                         estado_id=None):
        self.escritos.append({"paso": paso, "datos": dict(datos)})
        self.estado = {
            "id": estado_id or (len(self.escritos) + 100),
            "paso": paso, "datos": dict(datos),
            "chat_id": chat_id, "id_usuario": id_usuario,
        }
        return self.estado["id"]

    def _crear_reporte(self, datos, usuario, conn=None):
        self.insertados.append({"datos": dict(datos), "usuario": dict(usuario)})
        return True, {"id": 42, "folio": "RS-00042"}

    def _guardar_fotos(self, id_reporte, fotos, conn=None):
        self.fotos.append({"id_reporte": id_reporte, "fotos": list(fotos)})
        return len(fotos or [])

    def _cerrar_reporte(self, id_reporte, conn=None):
        self.cerrados.append(id_reporte)
        return True

    def _guarda_descripcion(self, id_reporte, descripcion, conn=None):
        self.descripciones.append({"id": id_reporte, "descripcion": descripcion})
        return True

    def _reporte_por_folio(self, folio, conn=None):
        return dict(self.reportes.get(folio)) if self.reportes.get(folio) else None

    def _reporte_por_id(self, id_reporte, conn=None):
        for reporte in self.reportes.values():
            if reporte.get("IdReporte") == int(id_reporte):
                return dict(reporte)
        return None

    def _tiene_acceso(self, id_reporte, nombre, conn=None):
        return self.acceso

    def _firma_reporte(self, id_reporte, conn=None):
        self.firmas.append(id_reporte)
        return {"url": "https://field.ecc-sa.com.mx/?firma=abc123",
                "token": "abc123", "nuevo": True}

    def _pdf_reporte(self, id_reporte, conn=None):
        self.pdfs.append(id_reporte)
        return b"%PDF-1.4", "RS-00042"

    # ── alta ────────────────────────────────────────────────────────────────
    def test_crear_pide_datos_resume_y_solo_con_si_inserta(self):
        r = wa_reportes.atender(datos("nuevo reporte para Cementos del Norte"),
                                persona=PERSONA)
        self.assertIn("máquina o línea", r.lower())
        r = wa_reportes.atender(datos("Línea 3 de envasado"), persona=PERSONA)
        self.assertIn("qué servicio", r.lower())
        r = wa_reportes.atender(datos("Cambio de rodamiento en el motor"),
                                persona=PERSONA)
        self.assertIn("participó", r.lower())
        r = wa_reportes.atender(datos("ninguno"), persona=PERSONA)
        self.assertIn("Responde «sí»", r)
        self.assertIn("Cementos del Norte", r)
        self.assertEqual(self.insertados, [])

        r = wa_reportes.atender(datos("sí"), persona=PERSONA)
        self.assertIn("RS-00042", r)
        self.assertEqual(len(self.insertados), 1)
        creado = self.insertados[0]["datos"]
        self.assertEqual(creado["cliente"], "Cementos del Norte")
        self.assertEqual(creado["maquina"], "Línea 3 de envasado")
        self.assertIn("rodamiento", creado["descripcion"])
        self.assertEqual(creado["tecnicos"], [])
        self.assertEqual(self.insertados[0]["usuario"]["nombre"],
                         "Daniel Perez")
        self.assertEqual(self.estado["paso"], wa_reportes.PASO_HECHO)

    def test_foto_durante_el_flujo_se_adjunta_al_confirmar(self):
        wa_reportes.atender(datos("nuevo reporte para Cementos del Norte"),
                            persona=PERSONA)
        r = wa_reportes.atender(datos(), persona=PERSONA, adjunto=FOTO)
        self.assertIn("máquina o línea", r.lower())
        wa_reportes.atender(datos("Línea 3"), persona=PERSONA)
        wa_reportes.atender(datos("Ajuste de banda"), persona=PERSONA)
        r = wa_reportes.atender(datos("ninguno"), persona=PERSONA)
        self.assertIn("Fotos: 1", r)
        wa_reportes.atender(datos("sí"), persona=PERSONA)
        self.assertEqual(len(self.fotos), 1)
        self.assertEqual(self.fotos[0]["fotos"][0]["nombre"], "foto.jpg")
        self.assertEqual(len(self.insertados), 1)

    def test_cancelar_no_inserta_ni_adjunta(self):
        wa_reportes.atender(datos("nuevo reporte para Cementos del Norte"),
                            persona=PERSONA)
        r = wa_reportes.atender(datos("cancelar"), persona=PERSONA)
        self.assertIn("No se guardó nada", r)
        self.assertEqual(self.insertados, [])
        self.assertEqual(self.fotos, [])
        self.assertEqual(self.estado["paso"], wa_reportes.PASO_CANCELADO)

    # ── cierre ──────────────────────────────────────────────────────────────
    def test_cerrar_valida_y_deja_estado_completado_con_pdf(self):
        r = wa_reportes.atender(datos("cerrar reporte RS-00042"),
                                persona=PERSONA)
        self.assertIn("Completado", r)
        self.assertIn("RS-00042", r)
        self.assertEqual(self.cerrados, [])
        r = wa_reportes.atender(datos("sí"), persona=PERSONA)
        self.assertIn("Completado", r)
        self.assertIn("/reportes/42/pdf", r)
        self.assertEqual(self.cerrados, [42])
        self.assertEqual(self.estado["paso"], wa_reportes.PASO_HECHO)

    def test_cerrar_pide_descripcion_si_falta(self):
        self.reportes["RS-00042"]["DescripcionServicio"] = None
        r = wa_reportes.atender(datos("cerrar reporte RS-00042"),
                                persona=PERSONA)
        self.assertIn("no tiene descripción", r.lower())
        self.assertEqual(self.cerrados, [])
        r = wa_reportes.atender(datos("Revisión de tablero eléctrico"),
                                persona=PERSONA)
        self.assertIn("Responde «sí»", r)
        wa_reportes.atender(datos("sí"), persona=PERSONA)
        self.assertEqual(self.descripciones[0]["descripcion"],
                         "Revisión de tablero eléctrico")
        self.assertEqual(self.cerrados, [42])

    def test_cerrar_sin_permisos_no_toca_nada(self):
        self.acceso = False
        r = wa_reportes.atender(datos_otro("cerrar reporte RS-00042"),
                                persona=OTRO)
        self.assertIn("no es tuyo", r)
        self.assertEqual(self.cerrados, [])
        self.assertEqual(self.descripciones, [])

    # ── firma y pdf ─────────────────────────────────────────────────────────
    def test_liga_de_firma_devuelve_enlace_y_texto(self):
        r = wa_reportes.atender(datos("liga de firma RS-00042"),
                                persona=PERSONA)
        self.assertIn("https://field.ecc-sa.com.mx/?firma=abc123", r)
        self.assertIn("UN SOLO USO", r)
        self.assertIn("Cementos del Norte", r)
        self.assertEqual(self.firmas, [42])

    def test_firma_sin_permisos_no_genera_token(self):
        self.acceso = False
        r = wa_reportes.atender(datos_otro("liga de firma RS-00042"),
                                persona=OTRO)
        self.assertIn("no es tuyo", r)
        self.assertEqual(self.firmas, [])

    def test_pdf_devuelve_enlace(self):
        r = wa_reportes.atender(datos("pdf del reporte RS-00042"),
                                persona=PERSONA)
        self.assertIn("https://field.ecc-sa.com.mx/reportes/42/pdf", r)
        self.assertEqual(self.pdfs, [42])

    # ── recordatorios ───────────────────────────────────────────────────────
    def test_recordar_sin_firmar_arma_la_lista(self):
        filas = [{
            "IdReporte": 42, "Folio": "RS-00042",
            "Cliente": "Cementos del Norte", "Tecnico": "Daniel Perez",
            "Fecha": datetime.date(2026, 11, 20), "DiasSinFirma": 5,
        }]
        self.doblar(wa_reportes, "_conexion",
                    lambda: ConexionFalsa(filas=filas))
        lista = wa_reportes.recordar_sin_firmar()
        self.assertEqual(len(lista), 1)
        item = lista[0]
        self.assertEqual(item["folio"], "RS-00042")
        self.assertEqual(item["cliente"], "Cementos del Norte")
        self.assertEqual(item["tecnico"], "Daniel Perez")
        self.assertEqual(item["dias_sin_firma"], 5)
        self.assertEqual(item["fecha"], "2026-11-20")
        self.assertIn("/reportes/42", item["enlace"])
        self.assertIn("/firma-remota", item["enlace_firma"])

    def test_recordar_sin_firmar_nunca_lanza(self):
        def revienta():
            raise RuntimeError("sin base")
        self.doblar(wa_reportes, "_conexion", revienta)
        self.assertEqual(wa_reportes.recordar_sin_firmar(), [])

    # ── puertas ─────────────────────────────────────────────────────────────
    def test_desconocido_no_entra(self):
        datos_ajenos = datos("nuevo reporte para Cementos del Norte")
        datos_ajenos["telefono"] = "529999999999"
        self.assertIsNone(wa_reportes.atender(datos_ajenos, persona=None))
        self.assertEqual(self.insertados, [])

    def test_grupo_no_se_atiende(self):
        datos_grupo = datos("nuevo reporte para Cementos del Norte")
        datos_grupo["chat_id"] = "123456789-987654@g.us"
        self.assertIsNone(wa_reportes.atender(datos_grupo, persona=PERSONA))

    def test_fallo_de_base_devuelve_mensaje_claro(self):
        def revienta(folio, conn=None):
            raise RuntimeError("sin base")
        self.doblar(wa_reportes, "_reporte_por_folio", revienta)
        r = wa_reportes.atender(datos("cerrar reporte RS-00042"),
                                persona=PERSONA)
        self.assertEqual(r, wa_reportes.TEXTO_FALLO)


if __name__ == "__main__":
    unittest.main()
