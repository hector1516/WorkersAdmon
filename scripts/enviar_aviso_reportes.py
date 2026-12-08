"""
Envía aviso por WhatsApp a todos los usuarios (excepto Oscar) sobre
la nueva funcionalidad de reportar problemas en las apps.

Ejecutar mañana a las 9:00 AM:
    python enviar_aviso_reportes.py

Requiere: openwa_client.py en el mismo directorio o en PYTHONPATH.
"""
import os
import sys

# Agregar el directorio raíz al path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from openwa_client import enviar_texto

# Teléfonos de los usuarios (formato: 52XXXXXXXXXX, sin espacios ni guiones)
# Oscar EXCLUIDO — agregar todos los usuarios excepto Oscar
# Para obtener la lista: SELECT Nombre, Telefono FROM HUB_Users WHERE Telefono IS NOT NULL
USUARIOS = [
    ("Héctor", "52XXXXXXXXXX"),       # TODO: reemplazar con número real
    ("Priscila", "52XXXXXXXXXX"),     # TODO: reemplazar con número real
    ("Rosy", "52XXXXXXXXXX"),         # TODO: reemplazar con número real
    # Agregar más usuarios aquí (todos menos Oscar)
]

MENSAJE = """🤖 *¡Nueva funcionalidad en tus apps!*

Hemos agregado un botón de *Reportar* (🐛) en la barra inferior de Admon y Field. Si encuentras un error, un botón que no funciona, o algo que se ve mal, ahora puedes reportarlo directamente desde la app.

*¿Cómo usarlo?*
1. Toca el botón 🐛 "Reportar" en la barra inferior
2. Escribe qué pasó (ej. "El botón de guardar no responde")
3. Toca "Enviar reporte"
4. ¡Listo! El equipo de IT lo recibe automáticamente

*¿Qué pasa después?*
- Un agente de IA analiza el problema y propone una solución
- Si es algo simple, se resuelve automáticamente
- Si es complejo, Héctor lo revisa y decide
- Te avisamos por aquí cuando quede resuelto ⏱️

*Tips:*
• Mientras más detalle des, más rápido se resuelve
• Puedes reportar desde cualquier pantalla
• No te preocupes por capturar la pantalla, la app lo hace sola 📸

*Bot Volt* 🤖 también está disponible (botón verde 💬) si necesitas ayuda con algo.

¡Gracias por ayudarnos a mejorar! 💪
"""


def obtener_usuarios_db():
    """Obtiene usuarios con teléfono de la BD (excepto Oscar)."""
    try:
        from eccsa_db import get_connection
        conn = get_connection()
        cur = conn.cursor()
        cur.execute("SELECT Nombre, Telefono FROM HUB_Users WHERE Telefono IS NOT NULL AND Telefono <> ''")
        rows = cur.fetchall()
        usuarios = []
        for nombre, tel in rows:
            if "oscar" in (nombre or "").lower():
                continue
            # Normalizar teléfono: quitar espacios, guiones, +52
            tel = (tel or "").strip().replace(" ", "").replace("-", "").replace("+", "")
            if tel.startswith("52") and len(tel) == 12:
                pass  # ya tiene código de país
            elif len(tel) == 10:
                tel = "52" + tel
            if len(tel) >= 12:
                usuarios.append((nombre, tel))
        return usuarios
    except Exception as e:
        print(f"⚠️ No se pudo leer de BD: {e}")
        print("Usando lista manual USUARIOS")
        return USUARIOS


def main():
    usuarios = obtener_usuarios_db()
    if not usuarios:
        print("❌ No se encontraron usuarios con teléfono.")
        return

    print(f"Enviando a {len(usuarios)} usuarios (Oscar excluido)...\n")
    enviados = 0
    fallidos = 0
    for nombre, telefono in usuarios:
        try:
            ok, msg = enviar_texto(telefono, MENSAJE)
            if ok:
                print(f"✅ Enviado a {nombre} ({telefono})")
                enviados += 1
            else:
                print(f"❌ Falló para {nombre} ({telefono}): {msg}")
                fallidos += 1
        except Exception as e:
            print(f"❌ Error para {nombre} ({telefono}): {e}")
            fallidos += 1

    print(f"\nResumen: {enviados} enviados, {fallidos} fallidos")


if __name__ == "__main__":
    main()
PYEOF