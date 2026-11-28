"""
Pruebas de la memoria corta del bot de WhatsApp (wa_memoria).

Lo que se vigila:

  · los mensajes salen en orden cronológico (viejo → nuevo);
  · solo salen los últimos `limite` de ESE chat, sin mezclar chats;
  · cada texto se recorta a 400 caracteres;
  · un chat sin mensajes y una base caída devuelven lista vacía, sin lanzar;
  · `resumen` arma «Usuario: … / Volt: …» y omite lo vacío;
  · `limpiar` solo cuenta lo viejo: este módulo no escribe nada.

La base es falsa y la hora se fija; no se toca SQL Server.

    python -m unittest tests.test_wa_memoria -v
"""
import os
import sys
import unittest
from datetime import datetime, timedelta

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import wa_memoria  # noqa: E402

# Jueves 26 nov 2026, 10:00 (hora de México).
HOY = datetime(2026, 11, 26, 10, 0)

CHAT = "5218123211516@c.us"
OTRO = "5218111111111@c.us"


# ─── Dobles ──────────────────────────────────────────────────────────────────

class BaseFalsa:
    """Conexión en memoria con HUB_WhatsappEntrante; registra lo que se ejecuta."""

    def __init__(self, filas=None, error=None):
        self.filas = list(filas or [])     # dict(id, chat, dir, texto, fecha)
        self.error = error
        self.ejecutadas = []               # SQL tal como llegó
        self.cerrada = False
        self.commits = 0

    def cursor(self, *a, **k):
        return CursorFalso(self)

    def commit(self):
        self.commits += 1

    def close(self):
        self.cerrada = True


class CursorFalso:
    def __init__(self, base):
        self.base = base
        self.todas = []

    def execute(self, sql, params=()):
        q = " ".join(str(sql).split()).upper()
        p = tuple(params or ())
        self.base.ejecutadas.append((str(sql), p))
        self.todas = []

        if self.base.error is not None:
            raise self.base.error

        if "FROM HUB_WHATSAPPENTRANTE" not in q:
            return

        if "COUNT(*)" in q:
            corte = p[0]
            self.todas = [(sum(1 for f in self.base.filas if f["fecha"] < corte),)]
            return

        tope, chat = p
        del_chat = [f for f in self.base.filas if f["chat"] == chat]
        del_chat.sort(key=lambda f: (f["fecha"], f["id"]), reverse=True)
        self.todas = [(f["chat"], f["dir"], f["texto"], f["fecha"])
                      for f in del_chat[:int(tope)]]

    def fetchall(self):
        return self.todas

    def fetchone(self):
        return self.todas[0] if self.todas else None

    def close(self):
        pass


def mensaje(id_, chat, dir_, texto, minutos):
    """Fila de HUB_WhatsappEntrante con fecha creciente según `minutos`."""
    return {"id": id_, "chat": chat, "dir": dir_, "texto": texto,
            "fecha": datetime(2026, 11, 26, 9, 0) + timedelta(minutes=minutos)}


class Memoria(unittest.TestCase):
    def setUp(self):
        self._ahora = wa_memoria.now_mx
        wa_memoria.now_mx = lambda: HOY

    def tearDown(self):
        wa_memoria.now_mx = self._ahora

    # ── orden y contenido ────────────────────────────────────────────────────
    def test_orden_cronologico(self):
        base = BaseFalsa([
            mensaje(3, CHAT, "OUT", "Claro, te paso el dato.", 3),
            mensaje(1, CHAT, "IN", "Hola, ¿me ayudas?", 1),
            mensaje(2, CHAT, "IN", "Es sobre un vale.", 2),
        ])
        salida = wa_memoria.contexto(CHAT, conn=base)
        self.assertEqual([m["texto"] for m in salida],
                         ["Hola, ¿me ayudas?", "Es sobre un vale.",
                          "Claro, te paso el dato."])
        self.assertEqual([m["dir"] for m in salida], ["IN", "IN", "OUT"])

    def test_direccion_desconocida_cuenta_como_entrante(self):
        base = BaseFalsa([mensaje(1, CHAT, "", "sin dirección", 1),
                          mensaje(2, CHAT, "out", "minúsculas", 2)])
        salida = wa_memoria.contexto(CHAT, conn=base)
        self.assertEqual([m["dir"] for m in salida], ["IN", "OUT"])

    def test_no_mezcla_chats(self):
        base = BaseFalsa([
            mensaje(1, CHAT, "IN", "mío", 1),
            mensaje(2, OTRO, "IN", "ajeno", 2),
            mensaje(3, CHAT, "OUT", "mío también", 3),
        ])
        salida = wa_memoria.contexto(CHAT, conn=base)
        self.assertEqual([m["texto"] for m in salida], ["mío", "mío también"])

    def test_limite_devuelve_los_ultimos(self):
        filas = [mensaje(i, CHAT, "IN", f"mensaje {i}", i) for i in range(1, 21)]
        base = BaseFalsa(filas)
        salida = wa_memoria.contexto(CHAT, limite=3, conn=base)
        self.assertEqual([m["texto"] for m in salida],
                         ["mensaje 18", "mensaje 19", "mensaje 20"])
        # TOP se pidió con el límite exacto
        sql, params = base.ejecutadas[0]
        self.assertEqual(params, (3, CHAT))

    def test_limite_invalido_no_consulta(self):
        base = BaseFalsa([mensaje(1, CHAT, "IN", "hola", 1)])
        self.assertEqual(wa_memoria.contexto(CHAT, limite=0, conn=base), [])
        self.assertEqual(len(base.ejecutadas), 0)

    def test_limite_ilegible_usa_el_default(self):
        base = BaseFalsa([mensaje(1, CHAT, "IN", "hola", 1)])
        salida = wa_memoria.contexto(CHAT, limite="basura", conn=base)
        self.assertEqual([m["texto"] for m in salida], ["hola"])
        self.assertEqual(base.ejecutadas[0][1], (wa_memoria.LIMITE_DEFECTO, CHAT))

    # ── recorte ──────────────────────────────────────────────────────────────
    def test_recorta_a_400(self):
        base = BaseFalsa([mensaje(1, CHAT, "IN", "x" * 900, 1)])
        salida = wa_memoria.contexto(CHAT, conn=base)
        self.assertEqual(len(salida[0]["texto"]), 400)
        self.assertEqual(salida[0]["texto"], "x" * 400)

    def test_texto_nulo_queda_vacio(self):
        base = BaseFalsa([mensaje(1, CHAT, "IN", None, 1)])
        salida = wa_memoria.contexto(CHAT, conn=base)
        self.assertEqual(salida[0]["texto"], "")

    # ── sin datos y errores ──────────────────────────────────────────────────
    def test_chat_vacio(self):
        base = BaseFalsa([])
        self.assertEqual(wa_memoria.contexto(CHAT, conn=base), [])
        self.assertEqual(wa_memoria.resumen(CHAT, conn=base), "")

    def test_chat_nulo_no_consulta(self):
        base = BaseFalsa([mensaje(1, CHAT, "IN", "hola", 1)])
        self.assertEqual(wa_memoria.contexto(None, conn=base), [])
        self.assertEqual(wa_memoria.contexto("", conn=base), [])
        self.assertEqual(len(base.ejecutadas), 0)

    def test_error_de_base_no_lanza(self):
        base = BaseFalsa(error=RuntimeError("sin conexión"))
        self.assertEqual(wa_memoria.contexto(CHAT, conn=base), [])
        self.assertEqual(wa_memoria.resumen(CHAT, conn=base), "")
        self.assertEqual(wa_memoria.limpiar(30, conn=base), 0)

    # ── resumen ──────────────────────────────────────────────────────────────
    def test_resumen_arma_la_cadena(self):
        base = BaseFalsa([
            mensaje(1, CHAT, "IN", "Hola", 1),
            mensaje(2, CHAT, "OUT", "¿En qué te ayudo?", 2),
            mensaje(3, CHAT, "OUT", "", 3),          # sin texto: se omite
        ])
        self.assertEqual(wa_memoria.resumen(CHAT, conn=base),
                         "Usuario: Hola / Volt: ¿En qué te ayudo?")

    def test_resumen_colapsa_espacios(self):
        base = BaseFalsa([mensaje(1, CHAT, "IN", "  dos \n\n líneas  ", 1)])
        self.assertEqual(wa_memoria.resumen(CHAT, conn=base),
                         "Usuario: dos líneas")

    # ── limpiar (solo cuenta) ────────────────────────────────────────────────
    def test_limpiar_cuenta_lo_viejo_sin_escribir(self):
        base = BaseFalsa([
            mensaje(1, CHAT, "IN", "viejo", 1),      # 26 nov
            mensaje(2, CHAT, "IN", "nuevo", 1),
        ])
        # La segunda fila se mueve a hoy; la primera se queda 60 días atrás.
        base.filas[0]["fecha"] = datetime(2026, 9, 27, 10, 0)
        base.filas[1]["fecha"] = HOY
        self.assertEqual(wa_memoria.limpiar(30, conn=base), 1)
        self.assertEqual(base.commits, 0)
        escrituras = [sql for sql, _ in base.ejecutadas
                      if not sql.strip().upper().startswith("SELECT")]
        self.assertEqual(escrituras, [])

    # ── la conexión que presta el llamador no se cierra ─────────────────────
    def test_no_cierra_la_conexion_del_llamador(self):
        base = BaseFalsa([mensaje(1, CHAT, "IN", "hola", 1)])
        wa_memoria.contexto(CHAT, conn=base)
        wa_memoria.resumen(CHAT, conn=base)
        wa_memoria.limpiar(30, conn=base)
        self.assertFalse(base.cerrada)


if __name__ == "__main__":
    unittest.main()
