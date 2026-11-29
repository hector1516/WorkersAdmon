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
MAX_INTERNO = 9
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


def _vigente(chat_id, ahora):
    dato = _estado.get(chat_id)
    if not dato:
        return None
    ambito, momento = dato
    if ahora - momento > VIGENCIA_SEG:
        _estado.pop(chat_id, None)
        return None
    return ambito


def tomar(chat_id, texto):
    """
    Devuelve `(ambito, numero)` si el texto es un número válido del menú
    mostrado. Consume la selección. Si no, devuelve None.
    """
    chat_id = str(chat_id or "").strip()
    if not chat_id:
        return None
    coincide = re.fullmatch(r"\s*(\d{1,2})\s*", str(texto or ""))
    if not coincide:
        return None
    numero = int(coincide.group(1))
    with _lock:
        ambito = _vigente(chat_id, time.monotonic())
        if not ambito:
            return None
        tope = MAX_INTERNO if ambito == "interno" else MAX_PUBLICO
        if not 1 <= numero <= tope:
            return None
        _estado.pop(chat_id, None)
        return ambito, numero


def limpiar(chat_id=None):
    """Borra el estado de un chat o de todos (pruebas y reinicios)."""
    with _lock:
        if chat_id is None:
            _estado.clear()
        else:
            _estado.pop(str(chat_id).strip(), None)
