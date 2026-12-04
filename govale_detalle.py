"""
govale_detalle.py - fechas reales del detalle de un vale en Go Vale
==================================================================

La lista de Go Vale muestra el folio, la fecha de creación y el saldo. El
detalle (botón de información de cada fila) agrega los movimientos:

    Creación             03/12/2026 - 11:12
    Envío                03/12/2026 - 11:12
    Redención desde Estación 03/12/2026 - 11:20

La redención es la fecha real de uso. Este módulo convierte ese texto en
fechas de base de datos y sincroniza un lote pequeño de vales por ciclo para
no abrir decenas de detalles cada vez.

No toca el portal fuera de lectura: solo abre el detalle y vuelve a la lista.
"""
import html
import os
import re
import time
from datetime import datetime

URL_VALES = "https://govale-digital.oxxogas.com/vouchers"

_MOV = re.compile(
    r"(Creaci[oó]n|Env[ií]o|Redenci[oó]n(?:\s+desde\s+Estaci[oó]n)?)"
    r"\s*(\d{2}/\d{2}/\d{4})\s*-\s*(\d{2}:\d{2})",
    re.IGNORECASE,
)
_FECHA_CREACION = re.compile(
    r"Fecha\s+de\s+creaci[oó]n:\s*(\d{2}/\d{2}/\d{4})",
    re.IGNORECASE,
)


def _fecha(dia, hora="00:00"):
    try:
        return datetime.strptime(f"{dia} {hora}", "%d/%m/%Y %H:%M")
    except (TypeError, ValueError):
        return None


def parsear_detalle(texto):
    """Devuelve las fechas del detalle de Go Vale.

    Claves: `fecha_creacion`, `fecha_envio`, `fecha_uso`.
    Si no aparece un movimiento, su valor es None.
    """
    limpio = html.unescape(str(texto or ""))
    salida = {"fecha_creacion": None, "fecha_envio": None, "fecha_uso": None}

    for etiqueta, dia, hora in _MOV.findall(limpio):
        valor = _fecha(dia, hora)
        if not valor:
            continue
        etiqueta = etiqueta.lower()
        if etiqueta.startswith("creaci"):
            salida["fecha_creacion"] = valor
        elif etiqueta.startswith("env"):
            salida["fecha_envio"] = valor
        elif etiqueta.startswith("redenci"):
            salida["fecha_uso"] = valor

    if salida["fecha_creacion"] is None:
        m = _FECHA_CREACION.search(limpio)
        if m:
            salida["fecha_creacion"] = _fecha(m.group(1))

    return salida


def _abrir_detalle(page, folio):
    """Abre el detalle de un folio en la lista y devuelve el texto visible."""
    abierto = False
    for _ in range(24):
        try:
            abierto = page.evaluate(
                """(folio) => {
                    const el = [...document.querySelectorAll('*')].find(
                        e => e.children.length === 0
                          && (e.innerText || '').trim() === folio
                    );
                    if (!el) return false;
                    const row = el.closest('tr');
                    const boton = row && row.querySelector('button.icon-button');
                    if (!boton) return false;
                    boton.click();
                    return true;
                }""",
                str(folio),
            )
        except Exception:
            abierto = False
        if abierto:
            break
        time.sleep(0.5)
    if not abierto:
        return None

    for _ in range(60):
        try:
            texto = page.inner_text("body")
        except Exception:
            texto = ""
        # El detalle pinta primero la cabecera y luego los movimientos. Se
        # espera hasta que aparezca al menos una hora; si no, se guardaría solo
        # la fecha (00:00) y perdería la hora real.
        if ("Movimientos" in texto and
                re.search(r"\d{2}/\d{2}/\d{4}\s*-\s*\d{2}:\d{2}", texto)):
            time.sleep(1)
            try:
                return page.inner_text("body")
            except Exception:
                return texto
        time.sleep(0.5)
    return None


def _volver_lista(page):
    try:
        page.goto(URL_VALES, wait_until="domcontentloaded", timeout=60000)
        time.sleep(4)
        # La ruta directa no siempre dispara el listado: el botón Vales es el
        # que monta la tabla. Se pulsa de nuevo para el siguiente folio.
        try:
            page.evaluate(
                """() => {
                    const b = [...document.querySelectorAll('li button')]
                        .find(x => (x.innerText || '').trim() === 'Vales');
                    if (b) b.click();
                }"""
            )
        except Exception:
            pass
        try:
            page.wait_for_selector(".containerQrs", timeout=30000)
        except Exception:
            pass
        time.sleep(5)
    except Exception:
        pass


def sincronizar_detalles(page, limite=12, folios=None):
    """Sincroniza un lote de detalles pendientes. Devuelve cuántos actualizó.

    `folios` son los que la página tiene visibles. Si se omiten, se usan los
    pendientes de toda la cache para el relleno histórico.
    """
    import eccsa_db as db

    try:
        limite = max(0, int(limite))
    except (TypeError, ValueError):
        limite = 8
    if limite <= 0:
        return 0

    try:
        folios = db.get_vales_para_detalle(limite, folios=folios)
    except Exception as exc:
        print(f"[govale_detalle] no pude leer pendientes: {exc}")
        return 0

    actualizados = 0
    for folio in folios:
        try:
            texto = _abrir_detalle(page, folio)
            fechas = parsear_detalle(texto or "")
            if fechas.get("fecha_creacion") or fechas.get("fecha_envio") or fechas.get("fecha_uso"):
                if db.actualizar_detalle_vale(folio, **fechas):
                    actualizados += 1
                    print(f"[govale_detalle] {folio}: {fechas}")
            else:
                # El detalle no trajo movimientos: se marca como visitado para
                # no abrirlo en cada ciclo. Se reintenta al día siguiente.
                db.marcar_detalle_vale(folio)
                print(f"[govale_detalle] {folio}: sin movimientos legibles")
        except Exception as exc:
            print(f"[govale_detalle] {folio}: {type(exc).__name__}: {exc}")
            try:
                db.marcar_detalle_vale(folio)
            except Exception:
                pass
        finally:
            _volver_lista(page)

    return actualizados


if __name__ == "__main__":
    print("Este módulo lo usa govale_vouchers_worker; no se ejecuta solo.")
