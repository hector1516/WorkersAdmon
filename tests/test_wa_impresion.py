"""
Pruebas de wa_impresion.py — impresion de PDFs en impresora Canon.

    python -m unittest tests.test_wa_impresion -v
"""
import os
import sys
import tempfile
import unittest
from unittest.mock import patch, MagicMock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_impresion  # noqa: E402


class TestEsIntencionImprimir(unittest.TestCase):
    def test_imprimir(self):
        self.assertTrue(wa_impresion.es_intencion_imprimir("imprimir"))
    def test_imprimelo(self):
        self.assertTrue(wa_impresion.es_intencion_imprimir("imprimelo"))
    def test_imprimeme(self):
        self.assertTrue(wa_impresion.es_intencion_imprimir("imprimeme"))
    def test_imprimemelo_acentos(self):
        self.assertTrue(wa_impresion.es_intencion_imprimir("imprimeme lo"))
    def test_imprimemelo_con_acento(self):
        self.assertTrue(wa_impresion.es_intencion_imprimir("imprímelo"))
    def test_imprimemelo_completo(self):
        self.assertTrue(wa_impresion.es_intencion_imprimir("imprímemelo"))
    def test_print(self):
        self.assertTrue(wa_impresion.es_intencion_imprimir("print"))
    def test_sacalo(self):
        self.assertTrue(wa_impresion.es_intencion_imprimir("sacalo"))
    def test_imprime_este_pdf(self):
        self.assertTrue(wa_impresion.es_intencion_imprimir("imprime este pdf"))
    def test_imprimir_este_documento(self):
        self.assertTrue(wa_impresion.es_intencion_imprimir("imprimir este documento"))
    def test_no_es_intencion(self):
        self.assertFalse(wa_impresion.es_intencion_imprimir("hola"))
    def test_no_es_intencion_vacio(self):
        self.assertFalse(wa_impresion.es_intencion_imprimir(""))
    def test_no_es_intencion_none(self):
        self.assertFalse(wa_impresion.es_intencion_imprimir(None))
    def test_no_es_intencion_numero(self):
        self.assertFalse(wa_impresion.es_intencion_imprimir("12345"))
    def test_imprimir_en_frase(self):
        self.assertTrue(wa_impresion.es_intencion_imprimir("oye imprime este pdf porfa"))


class TestImprimir(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp()
        self.pdf_path = os.path.join(self.tmpdir, "test.pdf")
        with open(self.pdf_path, "wb") as f:
            f.write(b"%PDF-1.4\n%%EOF\n")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_archivo_no_existe(self):
        resultado = wa_impresion.imprimir("/tmp/no_existe.pdf")
        self.assertFalse(resultado["ok"])
        self.assertIn("no encontrado", resultado["error"].lower())

    def test_archivo_vacio(self):
        vacio = os.path.join(self.tmpdir, "vacio.pdf")
        with open(vacio, "wb") as f:
            pass
        resultado = wa_impresion.imprimir(vacio)
        self.assertFalse(resultado["ok"])
        self.assertIn("vac", resultado["error"].lower())

    @patch("wa_impresion.subprocess.run")
    @patch("wa_impresion._enviar_raw_socket")
    def test_imprimir_exitoso(self, mock_socket, mock_gs):
        mock_gs.return_value = MagicMock(returncode=0, stderr="")
        mock_socket.return_value = (True, None)
        # Create a pcl file that gs "would" create
        pcl_path = self.pdf_path + ".pcl"
        with open(pcl_path, "wb") as f:
            f.write(b"PCL data")
        resultado = wa_impresion.imprimir(self.pdf_path, ip="10.0.0.1", puerto=9100)
        self.assertTrue(resultado["ok"])
        mock_gs.assert_called_once()
        mock_socket.assert_called_once()

    @patch("wa_impresion.subprocess.run")
    def test_ghostscript_falla(self, mock_gs):
        mock_gs.return_value = MagicMock(returncode=1, stderr="error")
        resultado = wa_impresion.imprimir(self.pdf_path, ip="10.0.0.1", puerto=9100)
        self.assertFalse(resultado["ok"])
        self.assertIn("convertir", resultado["error"].lower())

    @patch("wa_impresion.subprocess.run")
    @patch("wa_impresion._enviar_raw_socket")
    def test_socket_falla(self, mock_socket, mock_gs):
        mock_gs.return_value = MagicMock(returncode=0, stderr="")
        mock_socket.return_value = (False, "Connection refused")
        pcl_path = self.pdf_path + ".pcl"
        with open(pcl_path, "wb") as f:
            f.write(b"PCL data")
        resultado = wa_impresion.imprimir(self.pdf_path, ip="10.0.0.1", puerto=9100)
        self.assertFalse(resultado["ok"])
        self.assertIn("connection refused", resultado["error"].lower())

    @patch("wa_impresion.subprocess.run")
    def test_ghostscript_no_instalado(self, mock_gs):
        mock_gs.side_effect = FileNotFoundError("gs not found")
        resultado = wa_impresion.imprimir(self.pdf_path, ip="10.0.0.1", puerto=9100)
        self.assertFalse(resultado["ok"])
        self.assertIn("convertir", resultado["error"].lower())


class TestUltimoPdf(unittest.TestCase):
    def test_sin_conexion(self):
        resultado = wa_impresion.ultimo_pdf("chat1", conn=None)
        # Sin BD real, devuelve None (no lanza)
        self.assertIsNone(resultado)

    def test_con_mock(self):
        mock_conn = MagicMock()
        mock_cur = MagicMock()
        mock_conn.cursor.return_value.__enter__ = MagicMock(return_value=mock_cur)
        mock_conn.cursor.return_value.__exit__ = MagicMock(return_value=False)
        mock_cur.fetchone.return_value = (1, "/tmp/test.pdf", "test.pdf", "application/pdf")
        resultado = wa_impresion.ultimo_pdf("chat1", conn=mock_conn)
        self.assertIsNotNone(resultado)
        self.assertEqual(resultado["id"], 1)
        self.assertEqual(resultado["ruta"], "/tmp/test.pdf")

    def test_sin_resultado(self):
        mock_conn = MagicMock()
        mock_cur = MagicMock()
        mock_conn.cursor.return_value.__enter__ = MagicMock(return_value=mock_cur)
        mock_conn.cursor.return_value.__exit__ = MagicMock(return_value=False)
        mock_cur.fetchone.return_value = None
        resultado = wa_impresion.ultimo_pdf("chat1", conn=mock_conn)
        self.assertIsNone(resultado)


class TestRegistrarImpresion(unittest.TestCase):
    def test_no_lanza_sin_bd(self):
        # No debe lanzar aunque no haya BD
        try:
            wa_impresion.registrar_impresion("chat1", 1, "test.pdf", True)
        except Exception:
            self.fail("registrar_impresion lanzo excepcion")


class TestConfigImpresora(unittest.TestCase):
    def test_defaults(self):
        ip, puerto = wa_impresion._config_impresora(conn=None)
        self.assertEqual(ip, "10.188.141.28")
        self.assertEqual(puerto, 9100)

    def test_con_mock(self):
        mock_conn = MagicMock()
        mock_cur = MagicMock()
        mock_conn.cursor.return_value.__enter__ = MagicMock(return_value=mock_cur)
        mock_conn.cursor.return_value.__exit__ = MagicMock(return_value=False)
        mock_cur.fetchall.return_value = [("impresora_ip", "192.168.1.100"), ("impresora_puerto", "9101")]
        ip, puerto = wa_impresion._config_impresora(conn=mock_conn)
        self.assertEqual(ip, "192.168.1.100")
        self.assertEqual(puerto, 9101)


if __name__ == "__main__":
    unittest.main()
