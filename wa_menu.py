"""
wa_menu.py — memoria corta del menú numerado
============================================

Cuando el bot manda el menú, el siguiente mensaje puede ser un número
(«1», «2»…). Para que ese número no se confunda con una lectura de odómetro,
se guarda por chat y por 10 minutos qué menú se mostró. El primer número
válido consume la selección; después, un número solo vuelve a ser odómetro.

    marcar(chat_id, "interno"|"publico")
    tomar(chat_id, texto) -> (ambito, numero) | None
    limpiar(chat_id=None)

Sin base de datos y sin hilos externos: es estado de conversación efímero.
"""
import re
import threading
import time

VIGENCIA_SEG = 600
# Después de que vence, si la persona todavía contesta con un número, se le
# avisa que el menú caducó. Pasada esta gracia, el número vuelve a su cauce.
GRACIA_SEG = 3600
MAX_INTERNO = 10
MAX_PUBLICO = 5

_lock = threading.Lock()
_estado = {}


def marcar(chat_id, ambito):
    """Recuerda que a este chat se le acaba de mostrar el menú."""
    chat_id = str(chat_id or "").strip()
    if not chat_id:
        return
    with _lock:
        _estado[chat_id] = (str(ambito or "publico"), time.monotonic())


def tomar(chat_id, texto):
    """
    Devuelve `(ambito, numero)` si el texto es un número válido del menú
    mostrado. Consume la selección. Si el menú ya venció pero la persona
    contesta un número, devuelve `("expirado", numero)` para avisarle. Si no,
    devuelve None.
    """
    chat_id = str(chat_id or "").strip()
    if not chat_id:
        return None
    coincide = re.fullmatch(r"\s*(\d{1,2})\s*", str(texto or ""))
    if not coincide:
        return None
    numero = int(coincide.group(1))
    with _lock:
        dato = _estado.get(chat_id)
        if not dato:
            return None
        ambito, momento = dato
        edad = time.monotonic() - momento
        tope = MAX_INTERNO if ambito == "interno" else MAX_PUBLICO
        valido = 1 <= numero <= tope
        if edad <= VIGENCIA_SEG:
            if not valido:
                return None
            _estado.pop(chat_id, None)
            return ambito, numero
        _estado.pop(chat_id, None)
        if valido and edad <= VIGENCIA_SEG + GRACIA_SEG:
            return "expirado", numero
        return None


def limpiar(chat_id=None):
    """Borra el estado de un chat o de todos (pruebas y reinicios)."""
    with _lock:
        if chat_id is None:
            _estado.clear()
        else:
            _estado.pop(str(chat_id).strip(), None)
